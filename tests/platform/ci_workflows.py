"""The CI workflow table (docs/ci-workflows.md) against the workflow files (.github/workflows/*.yml and *.yaml).

The file is one table and nothing else, of five columns: the workflow (a short name linked to its YAML; one row may link
several files that share the other cells), what starts it automatically for each of the branches main, staging and
develop, and its mean active runtime. A branch cell names only automatic starts that do work, as labels joined by
` + `, or is `—`:
- `push`: a push to that branch that a job condition lets run;
- `PR`: a pull request into that branch (the target branch) that a job condition lets run; `release PR`: only the
  release pull request into it (develop -> staging, staging -> main), when every job condition that lets a pull request
  run provably refuses each other head (release_only), else `PR`; a trigger of the activity type `closed` alone starts
  no work on a pull request;
- `PR after Review 1`: a pull request into develop once its Review 1 exists. The reviews of this repository are records,
  and the hub of agent.dfx.swiss dispatches the light workflows (HUB_DISPATCHES) on the record itself; the gate
  ci-after-review-1.yml starts on a Review 1 comment and dispatches the same files. A dispatched file counts only while
  it declares the workflow_dispatch input `head`, without which neither dispatches it. The hub also dispatches them
  without a review for a pull request no task leads (ADR-1921, amendment of 2026-12-27) and for the pull request of a
  measuring run (ADR-2852), both into develop, so no other cell follows from it;
- `merge queue`: the merge queue of that branch (merge_group), only while the live setting MERGE_QUEUE says it is on;
- `schedule`, `comment`, `CI run`: schedule, issue_comment and workflow_run, which GitHub takes from the default
  branch's file only, so they belong to the develop cell, and only when a job condition lets the event run;
- `CI dispatch`: a dispatch by another workflow of this repository on that branch (DISPATCHES).
A reusable workflow (workflow_call) runs as jobs of its callers' runs, so its cells add the labels its callers give the
calling jobs.
Every cell of a workflow that starts only by hand (workflow_dispatch) and is dispatched by nothing, of a workflow
disabled on GitHub (STATES), of one whose every job is bound to another repository and of a canceller (every job skipped
on every trigger, or only calling a canceller) is `—`. The platform's light dispatch of ADR-1478 is behind a feature
switch and is not counted.

WORKFLOWS holds the canonical cells of every file, as the YAML gives them, and the digest of its full triggers, job
conditions, calls and dispatches. The table shows the canonical cells while GitHub Actions is enabled for the repository
(REPOSITORY_ACTIONS) and `—` in every branch cell while it is disabled, since then nothing starts (shown_cells); the
runtime cell and the rows of the platform checks do not depend on it. check_table() fails when
- a workflow file is linked by no row or by two, a link names no workflow file, or a row without a link is no
  GitHub-managed workflow of DYNAMIC (a one-to-one match);
- a file has no WORKFLOWS, STATES or PRIMARY entry, a file other than a canceller without a counted PRIMARY run has no
  FALLBACK entry, a file with a counted PRIMARY run or a canceller has a FALLBACK entry, a canceller has a recorded
  run, or an entry names no file;
- a state is recorded without the time it was read, or a file whose state was not read shows an automatic start;
- a recorded run is invalid (check_sample): more than 20 per sample, a repeated or invalid run ID, no event, invalid
  seconds, a created_at outside its window or out of order (newest first);
- an OBSOLETE entry names no file or a run not recorded for it, or lacks runs or a reason;
- the number of counted runs of a file differs from SAMPLE_COUNTS;
- a branch cell differs from the shown cell of a file of its row (a swapped or missing branch included);
- the digest of a file (digest_of) differs from WORKFLOWS: any change of an event, activity type, branch, path, cron,
  input, job condition, call or dispatched workflow fails until its cells are reviewed and its digest updated;
- the canonical cells contradict the YAML by the rules of the labels above (check_entry);
- DISPATCHES or HUB_DISPATCHES differs from what the workflow files dispatch and accept (check_dispatches);
- the runtime cell is not `—` for a canceller or a file without a counted run, or not mm:ss of the mean of its counted
  runs (rounded to the nearest second, half up);
- anything but the table is in the file;
- a check of .agent/ci.json has no row `[agent/<name>](../.agent/ci.json)`, no PLATFORM_CHECKS or no PLATFORM_SAMPLES
  entry, a row or entry names no check, the kind of an entry differs from the file, its cells differ from the
  controller's start rule (platform_labels), a sample is invalid, or its runtime is not the mean of its samples.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from operator import contains, eq
from typing import Any, NamedTuple

Cells = dict[str, str]
Run = tuple[int, str, int, str]
"""A recorded run: run ID, event, active seconds, created_at."""
PlatformRun = tuple[str, str, int, int, str, int]
"""A recorded status: created_at, context, seconds, pull request number, base branch, status ID."""


class Window(NamedTuple):
    """The period of the `created_at` of a sample's runs, in UTC, both ends included."""

    start: str
    end: str


class Obsolete(NamedTuple):
    """Recorded runs whose jobs differ from the jobs the file runs, and in what."""

    runs: tuple[int, ...]
    reason: str


class State(NamedTuple):
    """The state of a workflow's registration on GitHub and when it was read (None: not read)."""

    state: str
    read_at: str | None


class Setting(NamedTuple):
    """The repository-wide Actions switch, when it was read and by which call."""

    enabled: bool
    read_at: str
    call: str


REPOSITORY = "DFXswiss/agent"
DEFAULT_BRANCH = "develop"
BRANCHES = ("main", "staging", "develop")
RELEASE_HEADS = {"main": "staging", "staging": "develop"}
"""The head branch of the release pull request into each release branch (ADR-758)."""
NONE = "—"
MAX_SAMPLE = 20

# Live settings. They are no part of the repository. The session rules of the platform allow reads at GitHub only by the
# operations github.*, and none of them returns the state of a workflow, the Actions permissions or a branch rule.
# What is provable on 2026-12-28 follows from the runs of the current heads (github.get_job_logs); every other setting
# keeps its last recorded reading with its own date and was not read again on 2026-12-28 for that reason.

# GitHub starts workflows by push, pull_request and workflow_dispatch: develop cf8c728d, staging b8f7a476 and main
# 4f7fefbd each carry successful automatic runs of 2026-12-28.
REPOSITORY_ACTIONS = Setting(
    enabled=True,
    read_at="2026-12-28T16:12:28Z",
    call="github.get_job_logs of develop, staging and main: automatic runs on their current heads",
)

ACTIVE = "active"
UNREAD = "not read"
# ACTIVE at a time of 2026-12-28: a run of the file stands on a current head (github.get_job_logs of develop, staging,
# main and pull request 3758). A state of 2026-12-17: GET /repos/DFXswiss/agent/actions/workflows, the last reading of
# that list, which named the two agent-core files alone as disabled.
# UNREAD: the file is newer than that list and no run of it was seen on 2026-12-28; it starts only by hand or as a link
# of the canceller's chain, so no branch cell depends on its state.
STATES: dict[str, State] = {
    "agent-core-dev.yaml": State("disabled", "2026-12-17"),
    "agent-core-prd.yaml": State("disabled", "2026-12-17"),
    "auto-release-pr.yaml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "ci-after-review-1.yml": State(ACTIVE, "2026-12-17"),
    "ci-cancel-nothing.yml": State(ACTIVE, "2026-12-17"),
    "ci-cancel-platform-pr-check.yml": State(UNREAD, None),
    "ci-cancel-platform-runner.yml": State(UNREAD, None),
    "ci-cancel-platform-static.yml": State(UNREAD, None),
    "ci-cancel-platform-web-e2e.yml": State(UNREAD, None),
    "ci-cancel-platform-web.yml": State(UNREAD, None),
    "ci-cancel-test.yml": State(UNREAD, None),
    "ci-cancel.yml": State(ACTIVE, "2026-12-28T16:19:13Z"),
    "due-tests.yml": State(UNREAD, None),
    "heavy-results.yml": State(UNREAD, None),
    "platform-guest-linux.yml": State(ACTIVE, "2026-12-17"),
    "platform-heavy-results-check.yml": State(UNREAD, None),
    "platform-hub-volume.yml": State(UNREAD, None),
    "platform-pr-check.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "platform-release-gate.yml": State(ACTIVE, "2026-12-28T16:12:31Z"),
    "platform-release-source.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "platform-runner.yml": State(ACTIVE, "2026-12-17"),
    "platform-static.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "platform-web-e2e.yml": State(ACTIVE, "2026-12-17"),
    "platform-web.yml": State(ACTIVE, "2026-12-17"),
    "test.yml": State(ACTIVE, "2026-12-17"),
}


def disabled_of(states: dict[str, State]) -> frozenset[str]:
    """The files whose registration was read as anything but active."""
    return frozenset(file for file, (state, _) in states.items() if state not in (ACTIVE, UNREAD))


DISABLED = disabled_of(STATES)
# The branches whose merge queue is on (ADR-1458, ADR-1471): none. GET /repos/DFXswiss/agent/rules/branches/develop
# named no merge_queue rule on 2026-12-17, its last reading; no merge queue is applied (the correction of ADR-1921).
MERGE_QUEUE: frozenset[str] = frozenset()
# GitHub-managed workflows without a file that run: the workflow cell (`name`) and the branch cells of their row. None
# ran at the last reading of the workflow list (2026-12-17).
DYNAMIC: dict[str, dict[str, str]] = {}

# Measurements. The table holds no measured runtime until a measurement with the method below is recorded: every
# runtime cell is `—`. No operation github.* returns the created_at of a run or the times of its jobs, so the method
# cannot be carried out with them, and a time is never estimated or carried over.
#
# Method: the GitHub Actions REST API of DFXswiss/agent, nothing else.
# 1. GET /repos/DFXswiss/agent/actions/workflows: the state of every registration (STATES).
# 2. Per workflow file and per event of its `on` (workflow_call aside), all pages, merged:
#    GET .../actions/workflows/<file>/runs?status=success&event=<event>&per_page=100&created=<start>..<end>.
# 3. Of these only first attempts (run_attempt = 1) with a positive active time, the most recent up to 20 by created_at
#    of GET .../actions/runs/<id>, never by a time in a job log or of a commit.
# 4. Per run GET .../actions/runs/<id>/jobs?per_page=100, all pages: the active time is the length of the union of the
#    start-to-end intervals of its successful jobs, so queue time and gaps between jobs are not counted and parallel
#    jobs are not counted twice. Cancelled, failed and all-skipped runs do not count.
# 5. The runtime is the arithmetic mean of the active times of the counted runs.
# PRIMARY holds the runs of the last 30 days before the cutoff of the measurement, FALLBACK an older window and only for
# a file without a counted PRIMARY run. A run counts (counted_runs) only when its event is a trigger of the file and
# OBSOLETE does not name it as a run whose jobs differ from the jobs the file runs. Record such a run in OBSOLETE, with
# the job list that proves it, and keep it in its sample. An empty sample says that no run is recorded.
# A new measurement replaces a whole sample, the windows, SAMPLE_COUNTS and the table cell together.
# Limits: the sample is small for workflows that run rarely, runner speed varies, a run's work depends on its change,
# and a reusable workflow's own runs are manual starts, not the runs inside its callers. So a mean is no limit, no
# estimate of one run and no budget evidence: docs/ci-runner-budget.md holds the longest measured run per job.
#
# The default CI budget: this module holds none of it. tests/platform/test_ci_budget.py holds the inventory of the
# automatic jobs of each event (INVENTORY), which test_the_inventory_names_exactly_the_automatic_jobs_of_each_event
# compares with the workflow files, and the budget (BUDGET_SECONDS), which test_every_event_stays_within_the_budget
# proves for each event and test_600_seconds_pass_601_fail_and_an_unknown_time_never_counts at its limit. The private
# API repository also proves its budget with measured pairs, the times of its two light platform checks on one head.
# Such pairs do not apply here: .agent/ci.json has one light check, the controller does not serve this repository
# (PLATFORM_CI), so no event starts a platform check, and none has a sample (PLATFORM_SAMPLES).
# test_no_unaccounted_automatic_or_heavy_work there holds PLATFORM_CI to False: once the controller serves the
# repository, that test fails, and the light check needs a measured time in the budget of each event that starts it.
#
# The runs measured on 2026-12-17 (created 2026-11-18 to 2026-12-17T22:14:17Z) do not count and are not recorded: their
# created_at was not recorded, so no window holds them, and each of their files runs other jobs or steps since:
# - auto-release-pr.yaml, 20 runs 50162046259 to 50168041850: it dispatches the release source check and the release
#   gate, and a second step posts the light result of a head of develop (ADR-943, ADR-957, ADR-1821);
# - ci-after-review-1.yml, 20 runs 50159819488 to 50167785138: it looks for earlier dispatches, posts commit statuses
#   and dispatches platform-static for every change (ADR-1921, ADR-2111);
# - platform-guest-linux.yml, 12 runs 49248113468 to 49448085324: the job linux-root is new;
# - platform-pr-check.yml, 20 runs 50142602244 to 50164548369: three jobs instead of one, and the static checks run in
#   it (ADR-1998, ADR-2775);
# - platform-release-gate.yml, 20 runs 50104689569 to 50164277637: 17 of them started by schedule or workflow_run, which
#   start it no more, and the 3 of pull_request without its checkout and the two lists it judges (ADR-2559);
# - platform-release-source.yml, 20 runs 50103106487 to 50168054779: it reads the pull request from GitHub first, and a
#   dispatched run posts a commit status (ADR-943);
# - platform-runner.yml, 20 runs 48371783794 to 48389542297: all started by pull_request, which starts it no more
#   (ADR-863), and the job realhub is new;
# - platform-static.yml, 20 runs 50147591854 to 50165864488: it only checks its head and ends, without checkout or setup
#   (ADR-2775);
# - platform-web.yml, 20 runs 48542964247 to 50103357923: 6 of them started by push or pull_request, which start it no
#   more (ADR-889), and the jobs vitest and e2e-static are new (ADR-1998);
# - test.yml, 20 runs 49263535441 to 50163255370: its jobs post commit statuses, and the job cancelled is new
#   (ADR-2111).
#
# The windows are those of the last measurement and the older one before it, until a measurement sets its own.
PRIMARY_FROM = "2026-11-18T00:00:00Z"
PRIMARY_CUTOFF = "2026-12-17T22:14:17Z"
FALLBACK_FROM = "2026-10-01T00:00:00Z"
FALLBACK_CUTOFF = "2026-11-17T23:59:59Z"
WINDOWS = {
    "PRIMARY": Window(PRIMARY_FROM, PRIMARY_CUTOFF),
    "FALLBACK": Window(FALLBACK_FROM, FALLBACK_CUTOFF),
}
PRIMARY: dict[str, tuple[Run, ...]] = {
    "agent-core-dev.yaml": (),
    "agent-core-prd.yaml": (),
    "auto-release-pr.yaml": (),
    "ci-after-review-1.yml": (),
    "ci-cancel-nothing.yml": (),
    "ci-cancel-platform-pr-check.yml": (),
    "ci-cancel-platform-runner.yml": (),
    "ci-cancel-platform-static.yml": (),
    "ci-cancel-platform-web-e2e.yml": (),
    "ci-cancel-platform-web.yml": (),
    "ci-cancel-test.yml": (),
    "ci-cancel.yml": (),
    "due-tests.yml": (),
    "heavy-results.yml": (),
    "platform-guest-linux.yml": (),
    "platform-heavy-results-check.yml": (),
    "platform-hub-volume.yml": (),
    "platform-pr-check.yml": (),
    "platform-release-gate.yml": (),
    "platform-release-source.yml": (),
    "platform-runner.yml": (),
    "platform-static.yml": (),
    "platform-web-e2e.yml": (),
    "platform-web.yml": (),
    "test.yml": (),
}
# every file but the cancellers, which take no runner
FALLBACK: dict[str, tuple[Run, ...]] = {
    "agent-core-dev.yaml": (),
    "agent-core-prd.yaml": (),
    "auto-release-pr.yaml": (),
    "ci-after-review-1.yml": (),
    "due-tests.yml": (),
    "heavy-results.yml": (),
    "platform-guest-linux.yml": (),
    "platform-heavy-results-check.yml": (),
    "platform-hub-volume.yml": (),
    "platform-pr-check.yml": (),
    "platform-release-gate.yml": (),
    "platform-release-source.yml": (),
    "platform-runner.yml": (),
    "platform-static.yml": (),
    "platform-web-e2e.yml": (),
    "platform-web.yml": (),
    "test.yml": (),
}
OBSOLETE: dict[str, Obsolete] = {}
# The number of counted runs behind the runtime cell of each file that has one.
SAMPLE_COUNTS: dict[str, int] = {}

# The light workflows the hub dispatches on the head branch once the Review 1 record of the head exists (its job
# prflow.dispatch; `LIGHT` of src/agent_hub/coordinator/light.py, which a test keeps equal).
HUB_DISPATCHES = ("platform-pr-check.yml", "platform-static.yml")
# Dispatches of one workflow file by another (dispatcher, target, branch), those of the input `head` aside, which are
# `PR after Review 1`: the release automation starts the release source check on the head branch of each release pull
# request it opens, develop for the one into staging and staging for the one into main (ADR-943, addendum), and for the
# latter the release gate (ADR-1821, amendment of 2026-12-28). The release gate starts no workflow (default CI budget,
# ADR-1065 section 11).
DISPATCHES = (
    ("auto-release-pr.yaml", "platform-release-source.yml", "develop"),
    ("auto-release-pr.yaml", "platform-release-source.yml", "staging"),
    ("auto-release-pr.yaml", "platform-release-gate.yml", "staging"),
)


def _cells(main: str, staging: str, develop: str) -> Cells:
    return {"main": main, "staging": staging, "develop": develop}


OFF = _cells(NONE, NONE, NONE)
# the heavy suites start only by hand (ADR-2559): no automatic cell
SUITE = OFF

# The canonical branch cells and the digest (digest_of) of every workflow file.
WORKFLOWS: dict[str, dict[str, str]] = {
    "agent-core-dev.yaml": {**OFF, "digest": "7224d6ff2d9e6ffb"},
    "agent-core-prd.yaml": {**OFF, "digest": "8f195b3f01cc9445"},
    "auto-release-pr.yaml": {**_cells(NONE, "push", "push"), "digest": "216c84cc35bc6c93"},
    # the label is the gate's own start, on a Review 1 comment; the reviews of this repository are records, so in the
    # ordinary case the hub starts the light checks on the record of Review 1 (HUB_DISPATCHES), not this gate
    "ci-after-review-1.yml": {**_cells(NONE, NONE, "PR after Review 1"), "digest": "73e046d6a4976351"},
    "ci-cancel-nothing.yml": {**OFF, "digest": "a26ebfd9dddd333e"},
    # the links of the canceller's chain (ADR-957, addendum "One canceller row"): called only, no runner
    "ci-cancel-platform-pr-check.yml": {**OFF, "digest": "f9ac74bbd42cdc6c"},
    "ci-cancel-platform-runner.yml": {**OFF, "digest": "602aa15e85c7a0ed"},
    "ci-cancel-platform-static.yml": {**OFF, "digest": "0b736fa1b02e9938"},
    "ci-cancel-platform-web-e2e.yml": {**OFF, "digest": "57dcb8f0616dfeaa"},
    "ci-cancel-platform-web.yml": {**OFF, "digest": "a8dbcae06856a4d8"},
    "ci-cancel-test.yml": {**OFF, "digest": "95cb2e89e49a3c80"},
    "ci-cancel.yml": {**OFF, "digest": "80147968f4a4355d"},
    # the heavy test runs a branch touches, by hand only (ADR-2968)
    "due-tests.yml": {**OFF, "digest": "064320f5e8d7b3f5"},
    # every heavy suite on one commit of develop, by hand only
    "heavy-results.yml": {**OFF, "digest": "b8ca6e803e720cff"},
    "platform-guest-linux.yml": {**SUITE, "digest": "b6118241afadf437"},
    # the heavy results check of the release pull request develop -> staging: by hand only (ADR-2559)
    "platform-heavy-results-check.yml": {**OFF, "digest": "ebae5afee27fc93c"},
    # the volume run of the hub (ADR-1191 section 7): by hand only
    "platform-hub-volume.yml": {**OFF, "digest": "ecba9412e5040103"},
    "platform-pr-check.yml": {**_cells("push", "push", "push + PR after Review 1"), "digest": "2824c69bfa3a2391"},
    "platform-release-gate.yml": {
        **_cells("release PR", "CI dispatch", NONE),
        "digest": "1cb0e25a439f9a91",
    },
    "platform-release-source.yml": {**_cells("PR", "PR + CI dispatch", "CI dispatch"), "digest": "059e5365e0e3d83f"},
    "platform-runner.yml": {**SUITE, "digest": "0a5335d7701b8b7f"},
    "platform-static.yml": {**_cells("push", "push", "push + PR after Review 1"), "digest": "828e034239b08d7e"},
    "platform-web-e2e.yml": {**SUITE, "digest": "1947ff1e3026ad83"},
    "platform-web.yml": {**SUITE, "digest": "bef5403e4d5dc3f9"},
    "test.yml": {**SUITE, "digest": "d16eacdce406b10b"},
}

# The checks of the platform CI (.agent/ci.json, run by the CI controller of agent.dfx.swiss) are no GitHub Actions
# workflows: each has a row of its own, named by its commit status `agent/<name>` and linked to .agent/ci.json, and
# REPOSITORY_ACTIONS says nothing about it. While the controller serves this repository, its start rule
# (docs/platform/runbooks/ci-controller.md sections 10 and 11) starts a light check on a pull request once its Review 1
# exists, whatever its base, since the controller filters no base, and at once on the pull request of the one release
# rule the repository would get, develop>staging. A heavy check starts only by hand: the rule staging>main, which starts
# them by itself (ADR-1929), is one this repository never gets (ADR-2559).
# PLATFORM_CI says whether the controller serves the repository: no. Its switch is an entry in the controller's
# configuration, no part of the repository. Read with github.get_checks on 2026-12-28 from 16:12Z to 16:13Z: no commit
# status agent/<check> of .agent/ci.json and no aggregate agent/ci stands on develop cf8c728d, staging b8f7a476, main
# 4f7fefbd or the heads of the pull requests 3605, 3707, 3726, 3758, 3778, 3780, 3789, 3801, 3802, 3803 and 3810; the
# light checks of 3726, 3780 and 3802 had ended. The status agent/light-checks on some is the hub's display (ADR-2915)
# and no check of the file.
PLATFORM_CI = False
CI_JSON = ".agent/ci.json"
CI_JSON_LINK = f"../{CI_JSON}"
# Measurements of the platform checks. Method: the GitHub REST API, the 100 most recently updated pull requests (state
# all), the commit statuses of each one's current head, per pull request and check the latest successful status
# agent/<check> with a positive "passed in" duration, of these the most recent up to 20 per check. A status two pull
# requests share is one run and counts once. The last measurement, with this cutoff, found none, and none is recorded
# since, so every platform runtime is `—`.
PLATFORM_CUTOFF = "2026-12-17T23:39:47Z"
PLATFORM_SAMPLES: dict[str, tuple[PlatformRun, ...]] = {
    "agent/legacy": (),
    "agent/platform": (),
    "agent/static": (),
    "agent/web": (),
}

# The canonical branch cells and the kind of every check of .agent/ci.json.
PLATFORM_CHECKS: dict[str, dict[str, str]] = {
    "agent/legacy": {**OFF, "kind": "heavy"},
    "agent/platform": {**OFF, "kind": "heavy"},
    "agent/static": {**OFF, "kind": "light"},
    "agent/web": {**OFF, "kind": "heavy"},
}

HEADER = ("Workflow", *BRANCHES, "Ø mm:ss")
LABELS = (
    "push",
    "PR",
    "release PR",
    "PR after Review 1",
    "merge queue",
    "schedule",
    "comment",
    "CI run",
    "CI dispatch",
)
LINK_PREFIX = "../.github/workflows/"
PULLS = ("pull_request", "pull_request_target")


@dataclass(frozen=True)
class Records:
    """What check_table() compares the table and the files with: by default the records of this module."""

    workflows: dict[str, dict[str, str]] = field(default_factory=lambda: WORKFLOWS)
    states: dict[str, State] = field(default_factory=lambda: STATES)
    primary: dict[str, tuple[Run, ...]] = field(default_factory=lambda: PRIMARY)
    fallback: dict[str, tuple[Run, ...]] = field(default_factory=lambda: FALLBACK)
    obsolete: dict[str, Obsolete] = field(default_factory=lambda: OBSOLETE)
    windows: dict[str, Window] = field(default_factory=lambda: WINDOWS)
    counts: dict[str, int] = field(default_factory=lambda: SAMPLE_COUNTS)
    dynamic: dict[str, dict[str, str]] = field(default_factory=lambda: DYNAMIC)
    actions_enabled: bool = REPOSITORY_ACTIONS.enabled
    merge_queue: frozenset[str] = MERGE_QUEUE
    dispatches: tuple[tuple[str, str, str], ...] = DISPATCHES
    hub: tuple[str, ...] = HUB_DISPATCHES
    ci: dict[str, Any] | None = None
    platform: dict[str, dict[str, str]] = field(default_factory=lambda: PLATFORM_CHECKS)
    platform_samples: dict[str, tuple[PlatformRun, ...]] = field(default_factory=lambda: PLATFORM_SAMPLES)
    platform_ci: bool = PLATFORM_CI


# --- runtimes and samples


def format_mean(seconds: float) -> str:
    """mm:ss of `seconds`, rounded to the nearest second, half up."""
    whole = math.floor(seconds + 0.5)
    return f"{whole // 60:02d}:{whole % 60:02d}"


def mean_cell(seconds: list[int]) -> str:
    """The runtime cell of these active times: `—` without one, else their mean."""
    return format_mean(sum(seconds) / len(seconds)) if seconds else NONE


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_time(value: object) -> bool:
    """A time as GitHub writes `created_at`; times of this form compare as text."""
    return isinstance(value, str) and bool(
        re.fullmatch(
            r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z", value
        )
    )


def check_sample(file: str, sample: tuple[Run, ...], window: Window) -> list[str]:
    """The errors of a sample: at most 20 runs, unique positive run IDs, an event, positive whole seconds, and a
    created_at inside the window, newest first."""
    at = f"sample of {file}:"
    errors = [f"{at} {len(sample)} runs, at most {MAX_SAMPLE}"] if len(sample) > MAX_SAMPLE else []
    ids: set[int] = set()
    previous = None
    for run_id, event, seconds, created in sample:
        if not _positive(run_id) or run_id in ids:
            errors.append(f"{at} invalid or repeated run {run_id}")
        ids.add(run_id)
        if not (isinstance(event, str) and event):
            errors.append(f"{at} run {run_id} has no event")
        if not _positive(seconds):
            errors.append(f"{at} run {run_id} has invalid seconds")
        if not _is_time(created) or not window.start <= created <= window.end:
            errors.append(f"{at} run {run_id} created {created} is outside {window.start}..{window.end}")
            continue
        if previous is not None and created > previous:
            errors.append(f"{at} run {run_id} is not newest first")
        previous = created
    return errors


def counted_runs(
    file: str, sample: tuple[Run, ...], doc: dict[Any, Any] | None, obsolete: dict[str, Obsolete]
) -> tuple[Run, ...]:
    """The recorded runs that match the file's current configuration: their event is a trigger of the file (not
    workflow_call) and OBSOLETE does not name them. A GitHub-managed workflow without a file keeps every run."""
    if doc is None:
        return sample
    events = set(events_of(doc)) - {"workflow_call"}
    dropped = obsolete[file].runs if file in obsolete else ()
    return tuple(run for run in sample if run[1] in events and run[0] not in dropped)


def sample_of(file: str, doc: dict[Any, Any] | None, records: Records) -> tuple[Run, ...] | None:
    """The runs a runtime cell shows: the counted PRIMARY runs, or the counted FALLBACK runs when no PRIMARY run counts;
    None without a PRIMARY entry."""
    if file not in records.primary:
        return None
    recent = counted_runs(file, records.primary[file], doc, records.obsolete)
    return recent or counted_runs(file, records.fallback.get(file, ()), doc, records.obsolete)


# --- the workflow files


def triggers(doc: dict[Any, Any]) -> Any:
    """The `on` of a parsed workflow (PyYAML reads the key `on` as True)."""
    return doc.get("on", doc.get(True))


def events_of(doc: dict[Any, Any]) -> dict[str, Any]:
    on = triggers(doc)
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return dict(on or {})


def jobs_of(doc: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    return {name: job or {} for name, job in (doc.get("jobs") or {}).items()}


def _targets(script: str) -> list[str]:
    """The workflow files a step script dispatches: by the CLI or the REST call naming the file, or by a list, which is
    `LIGHT = {"<file>": ...}` of a script that runs the CLI and `const WORKFLOWS = [...]` of one that calls
    createWorkflowDispatch. A comment line dispatches nothing."""
    text = "\n".join(line for line in script.split("\n") if not line.lstrip().startswith(("#", "//")))
    file = r"([\w.-]+\.ya?ml)"
    targets = re.findall(rf"\bgh workflow run {file}", text)
    targets += re.findall(rf"/actions/workflows/{file}/dispatches", text)
    if re.search(r"""["']workflow["'], ["']run["']""", text):
        for block in re.findall(r"\bLIGHT = \{(.*?)\n\s*\}", text, re.DOTALL):
            targets += re.findall(rf"""^\s*["']{file}["']:""", block, re.MULTILINE)
    if "createWorkflowDispatch" in text:
        for block in re.findall(r"\bconst WORKFLOWS = \[([^\]]*)\]", text):
            targets += re.findall(rf"""["']{file}["']""", block)
    return targets


def dispatches_of(doc: dict[Any, Any]) -> list[str]:
    """The workflow files the steps of a workflow dispatch, each once."""
    found: set[str] = set()
    for job in jobs_of(doc).values():
        for step in job.get("steps") or []:
            for script in (step.get("run"), (step.get("with") or {}).get("script")):
                found.update(_targets(script) if isinstance(script, str) else [])
    return sorted(found)


def takes_head(doc: dict[Any, Any]) -> bool:
    """The file declares the workflow_dispatch input `head`: a light workflow that checks one head."""
    dispatch = events_of(doc).get("workflow_dispatch") or {}
    return "head" in (dispatch.get("inputs") or {})


def dispatched_files(files: dict[str, Any], hub: tuple[str, ...] = HUB_DISPATCHES) -> set[str]:
    """The files the hub or a workflow of the repository dispatches for a reviewed head."""
    targets = {*hub, *(target for doc in files.values() for target in dispatches_of(doc))}
    return {target for target in targets if target in files and takes_head(files[target])}


def digest_of(doc: dict[Any, Any]) -> str:
    """SHA-256 (first 16 hex digits) of the canonical JSON of `on`, the `if` and `uses` of every job and, where the
    workflow dispatches others, their files."""
    jobs = {name: {"if": job.get("if"), "uses": job.get("uses")} for name, job in jobs_of(doc).items()}
    content: dict[str, Any] = {"on": triggers(doc), "jobs": jobs}
    if dispatches := dispatches_of(doc):
        content["dispatches"] = dispatches
    text = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def called_file(job: dict[str, Any]) -> str | None:
    uses = job.get("uses")
    if isinstance(uses, str) and uses.startswith("./.github/workflows/"):
        return uses.removeprefix("./.github/workflows/")
    return None


def is_canceller(doc: dict[Any, Any], files: dict[str, Any], seen: frozenset[str] = frozenset()) -> bool:
    """Every job is skipped (`if: false`) or only calls a canceller: no job takes a runner."""
    jobs = jobs_of(doc)
    if not jobs:
        return False
    for job in jobs.values():
        if job.get("if") is False or str(job.get("if")).strip().lower() == "false":
            continue
        target = called_file(job)
        if target is None or target in seen or target not in files:
            return False
        if not is_canceller(files[target], files, seen | {target}):
            return False
    return True


def other_repository(doc: dict[Any, Any]) -> bool:
    """Every job is bound to another repository by `github.repository == '<name>'`."""
    jobs = jobs_of(doc)
    names = [re.fullmatch(r"\s*github\.repository == '([^']+)'\s*", str(job.get("if"))) for job in jobs.values()]
    return bool(jobs) and all(name is not None and name.group(1) != REPOSITORY for name in names)


def is_manual_only(doc: dict[Any, Any]) -> bool:
    events = set(events_of(doc))
    return bool(events) and events <= {"workflow_dispatch"}


def matches(cfg: Any, branch: str) -> bool:
    """Whether the branch filter of a push, pull_request or merge_group trigger matches `branch`."""
    cfg = cfg if isinstance(cfg, dict) else {}
    if "branches" in cfg:
        hit = False
        for pattern in cfg["branches"]:
            negate = pattern.startswith("!")
            if fnmatchcase(branch, pattern.lstrip("!").replace("**", "*")):
                hit = not negate
        return hit
    return branch not in cfg.get("branches-ignore", [])


# --- job conditions


@dataclass(frozen=True)
class OtherHead:
    """The head branch of any pull request but the one from `name`: all that is known of it is that it is not `name`."""

    name: str


@dataclass(frozen=True)
class PullRef:
    """The `github.ref` of a pull request, `refs/pull/<number>/merge`, whose number is not known."""

    def compared(self, text: str, holds: Callable[[str, str], bool]) -> bool | None:
        """`holds(ref, text)` without case: decided when `text` names no number, else false when no number of `text`
        makes it hold, and not known when one does."""
        text = text.casefold()
        numbers = re.findall(r"[0-9]+", text)
        if not numbers:
            return holds("refs/pull/1/merge", text)
        return None if any(holds(f"refs/pull/{number}/merge", text) for number in numbers) else False


Value = str | bool | list[Any] | OtherHead | PullRef | None
"""A value of a condition; None: not known from the event and the branch alone."""
_TOKEN = re.compile(r"'(?:[^']|'')*'|&&|\|\||[=!<>]=|[!<>(),]|[\w.*-]+")


def _truth(value: Value) -> bool | None:
    return None if value is None else bool(value)


def _join(left: Value, right: Value, wins: bool) -> bool | None:
    """`||` (True wins) or `&&` (False wins) of two values, one of which may be unknown."""
    sides = (_truth(left), _truth(right))
    if wins in sides:
        return wins
    return None if None in sides else not wins


def _equal(left: Value, right: Value) -> bool | None:
    """`left == right` without case, as GitHub compares texts; another head than `name` differs from `name` and may be
    every other text, and the ref of a pull request may hold every number."""
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    for value, text in ((left, right), (right, left)):
        if isinstance(value, OtherHead) and isinstance(text, str) and text.casefold() == value.name.casefold():
            return False
        if isinstance(value, PullRef) and isinstance(text, str):
            return value.compared(text, eq)
    return None


class _Condition:
    """Reads a condition of GitHub Actions with the `known` contexts (lower case); what is not known stays None."""

    def __init__(self, text: str, known: dict[str, Value]) -> None:
        if _TOKEN.sub("", text).strip():
            raise ValueError(f"unreadable condition: {text}")
        self.tokens: list[str] = _TOKEN.findall(text)
        self.known = known

    def read(self) -> bool | None:
        value = _truth(self._any())
        if self.tokens:
            raise ValueError(f"unread rest of a condition: {self.tokens}")
        return value

    def _take(self) -> str:
        if not self.tokens:
            raise ValueError("a condition ends early")
        return self.tokens.pop(0)

    def _next(self, token: str) -> bool:
        if self.tokens and self.tokens[0] == token:
            self.tokens.pop(0)
            return True
        return False

    def _any(self) -> Value:
        value = self._all()
        while self._next("||"):
            value = _join(value, self._all(), True)
        return value

    def _all(self) -> Value:
        value = self._compared()
        while self._next("&&"):
            value = _join(value, self._compared(), False)
        return value

    def _compared(self) -> Value:
        left = self._one()
        if not self.tokens or self.tokens[0] not in ("==", "!=", "<", ">", "<=", ">="):
            return left
        operator = self._take()
        equal = _equal(left, self._one())
        if operator not in ("==", "!=") or equal is None:
            return None
        return equal is (operator == "==")

    def _one(self) -> Value:
        token = self._take()
        if token == "!":
            value = _truth(self._one())
            return None if value is None else not value
        if token == "(":
            inner = self._any()
            if not self._next(")"):
                raise ValueError("a bracket of a condition is not closed")
            return inner
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        name = token.casefold()
        if not re.fullmatch(r"[\w.*-]+", name):
            raise ValueError(f"unexpected {token} in a condition")
        if self._next("("):
            return self._call(name)
        return name == "true" if name in ("true", "false") else self.known.get(name)

    def _call(self, name: str) -> Value:
        values: list[Value] = []
        while not self._next(")"):
            values.append(self._any())
            self._next(",")
        match name, values:
            case "always", []:
                return True
            case "fromjson", [str(text)]:
                loaded = json.loads(text)
                return loaded if isinstance(loaded, list) else None
            case "contains", [list(items), str(item)]:
                return item.casefold() in [str(one).casefold() for one in items]
            case "contains", [str(text), str(item)]:
                return item.casefold() in text.casefold()
            case "startswith", [str(text), str(start)]:
                return text.casefold().startswith(start.casefold())
        return _pull_ref_call(name, values)


def _pull_ref_call(name: str, values: list[Value]) -> bool | None:
    """`contains` and `startsWith` with the ref of a pull request; None for every other call."""
    match name, values:
        case "contains", [list(items), PullRef() as ref]:
            return None if any(ref.compared(str(one), eq) is None for one in items) else False
        case "contains", [PullRef() as ref, str(item)]:
            return ref.compared(item, contains)
        case "startswith", [PullRef() as ref, str(start)]:
            return ref.compared(start, str.startswith)
    return None


def _known(event: str, branch: str, head: str | OtherHead | None) -> dict[str, Value]:
    """The contexts an event gives for a branch: the pushed or dispatched branch, or the base of a pull request, whose
    head is `head` (None: any) and whose number is not known."""
    ref: Value = f"refs/heads/{branch}"
    if event == "pull_request":
        ref = PullRef()
    elif event == "merge_group":
        ref = f"refs/heads/gh-readonly-queue/{branch}/pr-1"
    known: dict[str, Value] = {"github.repository": REPOSITORY, "github.event_name": event, "github.ref": ref}
    base, source = (branch, head) if event in PULLS else ("", "")
    known |= {"github.base_ref": base, "github.event.pull_request.base.ref": base}
    if source is not None:
        known |= {"github.head_ref": source, "github.event.pull_request.head.ref": source}
    return known


def condition_allows(condition: Any, event: str, branch: str, head: str | OtherHead | None = None) -> bool:
    """Whether a job condition lets the job run on an event for a branch. What the event and the branch do not decide
    counts as allowed, and so does a condition this reader cannot read: a start is shown rather than hidden."""
    if condition is None or isinstance(condition, bool):
        return condition is not False
    text = re.sub(r"^\s*\$\{\{(.*)\}\}\s*$", r"\1", str(condition), flags=re.DOTALL)
    try:
        return _Condition(text, _known(event, branch, head)).read() is not False
    except ValueError:
        return True


def release_only(condition: Any, event: str, branch: str) -> bool:
    """Whether a job condition lets the release pull request into `branch` run and provably no other: it is false for
    every head but the release head. What is not decided for each of them (another head it names, the number of a pull
    request in its ref, startsWith, contains, an unreadable condition) is no proof."""
    head = RELEASE_HEADS.get(branch)
    return (
        head is not None
        and condition_allows(condition, event, branch, head)
        and not condition_allows(condition, event, branch, OtherHead(head))
    )


# --- the labels of a branch cell


def _pull_label(cfg: Any, conditions: list[Any], event: str, branch: str) -> set[str]:
    """`PR` or `release PR` of a pull request trigger, or nothing."""
    types = (cfg if isinstance(cfg, dict) else {}).get("types")
    if not matches(cfg, branch) or types in ("closed", ["closed"]):
        return set()
    allowed = [condition for condition in conditions if condition_allows(condition, event, branch)]
    if not allowed:
        return set()
    return {"release PR" if all(release_only(condition, event, branch) for condition in allowed) else "PR"}


def _branch_labels(on: dict[str, Any], conditions: list[Any], branch: str, merge_queue: frozenset[str]) -> set[str]:
    """The labels of the triggers that name a branch: push, the pull request events and merge_group."""

    def runs(event: str) -> bool:
        return (
            event in on
            and matches(on[event], branch)
            and any(condition_allows(condition, event, branch) for condition in conditions)
        )

    labels = {"push"} if runs("push") else set()
    for event in PULLS:
        if event in on:
            labels |= _pull_label(on[event], conditions, event, branch)
    if branch in merge_queue and runs("merge_group"):
        labels.add("merge queue")
    return labels


def _default_branch_labels(on: dict[str, Any], conditions: list[Any], dispatched: bool) -> set[str]:
    """The labels of the develop cell from the events GitHub takes from the default branch's file, and of the gate."""
    gate = any("First review with " in str(condition) for condition in conditions)
    events = {"schedule": "schedule", "workflow_run": "CI run"} | ({} if gate else {"issue_comment": "comment"})
    labels = {
        label
        for event, label in events.items()
        if event in on and any(condition_allows(condition, event, DEFAULT_BRANCH) for condition in conditions)
    }
    return labels | ({"PR after Review 1"} if gate or dispatched else set())


def expected_labels(
    file: str,
    files: dict[str, Any],
    branch: str,
    *,
    disabled: frozenset[str] = DISABLED,
    merge_queue: frozenset[str] = MERGE_QUEUE,
    dispatches: tuple[tuple[str, str, str], ...] = DISPATCHES,
    hub: tuple[str, ...] = HUB_DISPATCHES,
    seen: frozenset[str] = frozenset(),
    calling: str | None = None,
) -> set[str]:
    """The labels the YAML gives a branch cell, by the rules of the module docstring; with `calling` only those of the
    jobs that call that file."""
    doc = files[file]
    if file in disabled or is_canceller(doc, files) or other_repository(doc):
        return set()
    on = events_of(doc)
    conditions = [job.get("if") for job in jobs_of(doc).values() if calling is None or called_file(job) == calling]
    labels = _branch_labels(on, conditions, branch, merge_queue)
    if (
        "workflow_dispatch" in on
        and (file, branch) in {(target, on_branch) for _, target, on_branch in dispatches}
        and any(condition_allows(condition, "workflow_dispatch", branch) for condition in conditions)
    ):
        labels.add("CI dispatch")
    if branch == DEFAULT_BRANCH:
        labels |= _default_branch_labels(on, conditions, takes_head(doc) and file in dispatched_files(files, hub))
    if "workflow_call" not in on:
        return labels
    settings: dict[str, Any] = {
        "disabled": disabled,
        "merge_queue": merge_queue,
        "dispatches": dispatches,
        "hub": hub,
        "seen": seen | {file},
    }
    for caller, caller_doc in sorted(files.items()):
        if caller not in seen | {file} and any(called_file(job) == file for job in jobs_of(caller_doc).values()):
            labels |= expected_labels(caller, files, branch, **settings, calling=file)
    return labels


def shown_cells(entry: dict[str, str], actions_enabled: bool) -> Cells:
    """The branch cells the table shows: the canonical ones while Actions is enabled for the repository, else `—`."""
    return {branch: entry[branch] if actions_enabled else NONE for branch in BRANCHES}


def parse_cell(cell: str) -> tuple[set[str], str | None]:
    if cell == NONE:
        return set(), None
    parts = cell.split(" + ")
    bad = next((part for part in parts if part not in LABELS), None)
    if bad is not None:
        return set(), f'unknown label "{bad}" (allowed: {", ".join(LABELS)}, {NONE})'
    if len(set(parts)) != len(parts):
        return set(), f'a label repeats in "{cell}"'
    return set(parts), None


def check_entry(file: str, files: dict[str, Any], entry: dict[str, str], **settings: Any) -> list[str]:
    """The errors of a WORKFLOWS entry against its YAML."""
    errors = []
    actual = digest_of(files[file])
    if entry.get("digest") != actual:
        errors.append(
            f"{file}: triggers, job conditions, calls or dispatches changed (digest {actual}); "
            "review its cells and digest"
        )
    for branch in BRANCHES:
        got, error = parse_cell(entry[branch])
        if error:
            errors.append(f"{file} {branch}: {error}")
            continue
        want = " + ".join(sorted(expected_labels(file, files, branch, **settings)))
        have = " + ".join(sorted(got))
        if want != have:
            errors.append(f'{file} {branch}: the YAML gives "{want or NONE}", the cell "{entry[branch]}"')
    return errors


def check_dispatches(
    files: dict[str, Any], dispatches: tuple[tuple[str, str, str], ...], hub: tuple[str, ...]
) -> list[str]:
    """The errors of DISPATCHES and HUB_DISPATCHES against what the workflow files dispatch and accept."""
    errors = [
        f"HUB_DISPATCHES names {file}, which declares no workflow_dispatch input head"
        for file in hub
        if file not in files or not takes_head(files[file])
    ]
    found = {
        (file, target)
        for file, doc in files.items()
        for target in dispatches_of(doc)
        if target not in files or not takes_head(files[target])
    }
    recorded = {(file, target) for file, target, _ in dispatches}
    errors += [f"DISPATCHES lacks {file} -> {target}" for file, target in sorted(found - recorded)]
    errors += [
        f"DISPATCHES names {file} -> {target}, which {file} does not dispatch"
        for file, target in sorted(recorded - found)
    ]
    for file, target, branch in dispatches:
        if branch not in BRANCHES:
            errors.append(f"DISPATCHES names the branch {branch} for {file} -> {target}")
        if "workflow_dispatch" not in events_of(files.get(target, {})):
            errors.append(f"DISPATCHES names {target}, which has no workflow_dispatch trigger")
    return errors


# --- the table


def parse_table(md: str) -> tuple[list[tuple[int, list[str]]], list[str]]:
    """The rows of the table (line number, cells); the file holds nothing else."""
    errors: list[str] = []
    rows: list[tuple[int, list[str]]] = []
    header: list[str] | None = None
    for number, line in enumerate(md.split("\n"), 1):
        if line.strip() == "":
            continue
        if not line.startswith("|"):
            errors.append(f"line {number}: the file holds only the table: {line}")
            continue
        body = line[1:-1] if line.endswith("|") else line[1:]
        parts = [cell.strip() for cell in body.split("|")]
        if header is None:
            header = parts
        elif all(re.fullmatch(r":?-+:?", cell) for cell in parts):
            continue
        else:
            rows.append((number, parts))
    if header is None or tuple(header) != HEADER:
        errors.append(f"the table header must be: {' | '.join(HEADER)}")
    return rows, errors


def files_of(cell: str, dynamic: dict[str, dict[str, str]]) -> tuple[list[str], str | None]:
    """The files a workflow cell links, the checks `[agent/<name>](../.agent/ci.json)` it links, or the GitHub-managed
    workflow it names."""
    links = re.findall(r"\[([^\]]+)\]\(([^)]*)\)", cell)
    if not links:
        named = [file for file, entry in dynamic.items() if entry.get("name") == cell]
        if named:
            return named, None
        return [], f'"{cell}" links no workflow file and is no GitHub-managed workflow'
    keys = []
    for text, link in links:
        if link == CI_JSON_LINK and re.fullmatch(r"agent/[a-z0-9-]+", text):
            keys.append(text)
        elif re.fullmatch(r"\.\./\.github/workflows/[^/]+\.ya?ml", link):
            keys.append(link.removeprefix(LINK_PREFIX))
        else:
            return [], f"link {link} is not {LINK_PREFIX}<file>.yml or .yaml, or [agent/<check>]({CI_JSON_LINK})"
    return keys, None


# --- the checks of the platform CI


def platform_labels(kind: str, branch: str, *, on: bool = PLATFORM_CI) -> set[str]:
    """The labels of a check of .agent/ci.json for a branch cell, by the controller's start rule (PLATFORM_CHECKS)."""
    if not on or kind != "light":
        return set()
    return {"PR after Review 1", "release PR"} if branch == "staging" else {"PR after Review 1"}


def platform_mean(sample: tuple[PlatformRun, ...]) -> str:
    """The runtime cell of a platform check: each status counts once, also when two pull requests share its head."""
    return mean_cell(list({run[5]: run[2] for run in sample}.values()))


def check_platform(
    ci: dict[str, Any] | None, platform: dict[str, dict[str, str]], *, on: bool = PLATFORM_CI
) -> list[str]:
    """The errors of PLATFORM_CHECKS against .agent/ci.json: a missing or extra check, a changed kind, a wrong cell."""
    if ci is None:
        return [f"{CI_JSON} is needed to check PLATFORM_CHECKS"] if platform else []
    kinds = {f"agent/{check['name']}": check.get("kind", "heavy") for check in ci.get("checks", [])}
    errors = [f"PLATFORM_CHECKS entry {key} has no check in {CI_JSON}" for key in platform if key not in kinds]
    for key, kind in kinds.items():
        entry = platform.get(key)
        if entry is None:
            errors.append(f"PLATFORM_CHECKS has no entry for {key} of {CI_JSON}")
            continue
        if entry["kind"] != kind:
            errors.append(f"{key}: kind {kind} in {CI_JSON}, {entry['kind']} in PLATFORM_CHECKS; review its cells")
        for branch in BRANCHES:
            got, error = parse_cell(entry[branch])
            want = platform_labels(kind, branch, on=on)
            if error or got != want:
                shown = " + ".join(sorted(want)) or NONE
                errors.append(f'{key} {branch}: the controller gives "{shown}", the cell "{entry[branch]}"')
    return errors


def check_platform_samples(
    samples: dict[str, tuple[PlatformRun, ...]], platform: dict[str, dict[str, str]], cutoff: str = PLATFORM_CUTOFF
) -> list[str]:
    """The errors of PLATFORM_SAMPLES: a check without an entry, an entry without a check, an invalid sample."""
    errors = [f"PLATFORM_SAMPLES has no entry for {key}" for key in platform if key not in samples]
    errors += [f"PLATFORM_SAMPLES entry {key} is no check of PLATFORM_CHECKS" for key in samples if key not in platform]
    for key, sample in samples.items():
        if len(sample) > MAX_SAMPLE:
            errors.append(f"sample of {key}: {len(sample)} statuses, at most {MAX_SAMPLE}")
        previous = None
        for number, run in enumerate(sample):
            found = _status_errors(key, run, sample[:number], cutoff)
            errors += [f"sample of {key}: status {run[5]} {error}" for error in found]
            if _is_time(run[0]):
                if previous is not None and run[0] > previous:
                    errors.append(f"sample of {key}: status {run[5]} is not newest first")
                previous = run[0]
    return errors


def _status_errors(key: str, run: PlatformRun, before: tuple[PlatformRun, ...], cutoff: str) -> list[str]:
    """What is wrong with one recorded status; `before` holds the records of the sample before it."""
    created, context, seconds, number, base, status = run
    errors = []
    if context != key:
        errors.append(f"has context {context}")
    if not _positive(seconds):
        errors.append("has invalid seconds")
    # any base counts, also a feature branch: the controller filters none
    if not _positive(number) or not (isinstance(base, str) and base) or not _positive(status):
        errors.append("has an invalid pull request, base or ID")
    if not _is_time(created) or created > cutoff:
        errors.append(f"created {created} is not before {cutoff}")
    # several pull requests may share one head and so its status, each recorded once with the same time and seconds
    if any(other[5] == status and (other[:3] != run[:3] or other[3] == number) for other in before):
        errors.append("repeats")
    return errors


# --- the whole table


def check_table(md: str, files: dict[str, Any], **records: Any) -> list[str]:
    """Every error of the table `md` against `files` ({file name: parsed YAML} of .github/workflows) and the records
    of this module, each of which `records` may replace (Records); `ci` is the parsed .agent/ci.json."""
    using = Records(**records)
    rows, errors = parse_table(md)
    seen: set[str] = set()
    for number, row in rows:
        errors += [f"line {number}: {error}" for error in _check_row(row, files, using, seen)]
    errors += [f"missing row for {key}" for key in (*files, *using.dynamic, *using.platform) if key not in seen]
    errors += _check_entries(files, using)
    errors += _check_states(files, using)
    errors += check_dispatches(files, using.dispatches, using.hub)
    errors += _check_sample_entries(files, using)
    errors += _check_obsolete(files, using)
    errors += _check_counts(files, using)
    errors += check_platform(using.ci, using.platform, on=using.platform_ci)
    errors += check_platform_samples(using.platform_samples, using.platform)
    return errors


def _check_row(row: list[str], files: dict[str, Any], using: Records, seen: set[str]) -> list[str]:
    """The errors of one table row; adds the files it names to `seen`."""
    if len(row) != len(HEADER):
        return [f"{len(row)} cells, expected {len(HEADER)}"]
    workflow_cell, *branch_cells, runtime = row
    linked, error = files_of(workflow_cell, using.dynamic)
    if error:
        return [error]
    errors = []
    for file in linked:
        if file in seen:
            errors.append(f"{file} is in two rows")
            continue
        seen.add(file)
        if file not in using.dynamic and file not in using.platform and file not in files:
            errors.append(f"{file} is no file under .github/workflows and no check of {CI_JSON}")
            continue
        errors += [
            f"{branch} of {file} must be: {want}"
            for (branch, want), cell in zip(_cells_of(file, using).items(), branch_cells, strict=False)
            if cell != want
        ]
        errors += _check_runtime(file, runtime, files, using)
    return errors


def _cells_of(file: str, using: Records) -> Cells:
    """The branch cells the row of a file shows; none for a file without an entry, which fails on its own."""
    if file in using.platform:
        return shown_cells(using.platform[file], True)
    entry = using.dynamic.get(file) or using.workflows.get(file)
    return shown_cells(entry, using.actions_enabled) if entry else {}


def _check_runtime(file: str, runtime: str, files: dict[str, Any], using: Records) -> list[str]:
    if file in files and is_canceller(files[file], files):
        return [] if runtime == NONE else [f"{file} has only skipped jobs and must show {NONE}, not {runtime}"]
    if file in using.platform:
        want = platform_mean(using.platform_samples.get(file, ()))
    else:
        sample = sample_of(file, files.get(file), using)
        if sample is None:  # no PRIMARY entry, which fails on its own
            return []
        want = mean_cell([run[2] for run in sample])
    return [] if runtime == want else [f"{file} must show {want} as measured, not {runtime}"]


def _check_entries(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of WORKFLOWS against the files."""
    errors = [f"WORKFLOWS entry {file} has no file" for file in using.workflows if file not in files]
    settings: dict[str, Any] = {
        "disabled": disabled_of(using.states),
        "merge_queue": using.merge_queue,
        "dispatches": using.dispatches,
        "hub": using.hub,
    }
    for file in files:
        if file in using.workflows:
            errors += check_entry(file, files, using.workflows[file], **settings)
        else:
            errors.append(f"WORKFLOWS has no entry for {file}")
    return errors


def _check_states(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of STATES: a file without an entry, an entry without a file, a reading without its time, and an
    automatic cell that rests on a state nobody read."""
    errors = [f"STATES has no entry for {file}" for file in files if file not in using.states]
    for file, (state, read_at) in using.states.items():
        if file not in files:
            errors.append(f"STATES entry {file} has no file")
        if state == UNREAD:
            cells = using.workflows.get(file, OFF)
            if read_at is not None:
                errors.append(f"STATES entry {file} was not read, but names {read_at}")
            if any(cells[branch] != NONE for branch in BRANCHES):
                errors.append(f"STATES entry {file} was not read, but its cells name an automatic start")
        elif not state or not (_is_time(read_at) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", read_at or "")):
            errors.append(f"STATES entry {file} needs a state and the time it was read")
    return errors


def _check_sample_entries(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of PRIMARY and FALLBACK: a missing entry, one that must not be there, and invalid runs."""
    errors = []
    skipping = {file for file, doc in files.items() if is_canceller(doc, files)}
    counted = {
        file: bool(counted_runs(file, sample, files.get(file), using.obsolete))
        for file, sample in using.primary.items()
    }
    for file in (*files, *using.dynamic):
        if file not in using.primary:
            errors.append(f"PRIMARY has no entry for {file}")
        elif not counted[file] and file not in skipping and file not in using.fallback:
            errors.append(f"FALLBACK has no entry for {file}, which has no counted PRIMARY run")
    for name, samples in (("PRIMARY", using.primary), ("FALLBACK", using.fallback)):
        for file, sample in samples.items():
            if file not in files and file not in using.dynamic:
                errors.append(f"{name} sample for {file}, which is no workflow")
            elif file in skipping and (name == "FALLBACK" or sample):
                errors.append(f"{name} sample for {file}, whose jobs only skip")
            elif name == "FALLBACK" and counted.get(file):
                errors.append(f"FALLBACK sample for {file}, which has a counted PRIMARY run")
            errors += check_sample(file, sample, using.windows[name])
    return errors


def _check_obsolete(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of OBSOLETE: an entry without a file, for a run not recorded for the file, or without its evidence."""
    errors = []
    for file, (runs, reason) in using.obsolete.items():
        if file not in files:
            errors.append(f"OBSOLETE entry {file} has no file")
        else:
            recorded = {run[0] for run in (*using.primary.get(file, ()), *using.fallback.get(file, ()))}
            errors += [
                f"OBSOLETE entry {file} names run {run}, which is not recorded for it"
                for run in runs
                if run not in recorded
            ]
        if not runs or not reason:
            errors.append(f"OBSOLETE entry {file} needs runs and a reason")
    return errors


def _check_counts(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of SAMPLE_COUNTS, the number of counted runs behind each runtime cell."""
    known = {file: len(sample_of(file, files.get(file), using) or ()) for file in (*files, *using.dynamic)}
    errors = [f"sample count for {file}, which is no workflow" for file in using.counts if file not in known]
    errors += [
        f"sample count of {file} must be {n}, not {using.counts.get(file, 0)}"
        for file, n in known.items()
        if using.counts.get(file, 0) != n
    ]
    return errors
