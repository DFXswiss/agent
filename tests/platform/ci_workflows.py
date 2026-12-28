"""The CI workflow table (docs/ci-workflows.md) against the workflow files (.github/workflows/*.yml and *.yaml).

The file is one table and nothing else, of five columns: the workflow (a short name linked to its YAML; one row may link
several files that share the other cells), what starts it automatically for each of the branches main, staging and
develop, and its mean active runtime. A branch cell names only automatic starts that do work, as labels joined by
` + `, or is `—`:
- `push`: a push to that branch;
- `PR`: a pull request into that branch (the target branch); `release PR`: only the release pull request into it
  (staging -> main), as its job conditions require;
- `PR after Review 1`: a pull request into develop once its Review 1 comment exists (the gate ci-after-review-1.yml
  starts on the comment and dispatches the light workflows, which declare the input `head`, by itself; the platform
  starts the gate for a head the same way, ADR-1145);
- `merge queue`: the merge queue of that branch (merge_group), only while the live setting MERGE_QUEUE says it is on;
- `schedule`, `comment`, `CI run`: schedule, issue_comment and workflow_run, which GitHub takes from the default
  branch's file only, so they belong to the develop cell;
- `CI dispatch`: a dispatch by another workflow of this repository on that branch (DISPATCHES).
A reusable workflow (workflow_call) runs as jobs of its callers' runs, so its cells add the cells of every caller whose
calling job's branch condition holds for the branch.
Every cell of a workflow that starts only by hand (workflow_dispatch), of a workflow disabled on GitHub, of one whose
every job is bound to another repository and of a canceller (every job skipped on every trigger, or only calling a
canceller) is `—`. The platform's light dispatch of ADR-1478 is behind a feature switch and is not counted.

WORKFLOWS holds the canonical cells of every file and the digest of its full triggers and job conditions; SAMPLES
holds the measured runs. check_table() fails when
- a workflow file is linked by no row or by two, a link names no workflow file, or a row without a link is no
  GitHub-managed workflow of DYNAMIC (a one-to-one match); also a file without a WORKFLOWS entry and an entry without
  a file;
- a branch cell differs from the canonical cell of a file of its row (a swapped or missing branch included);
- the digest of a file's `on` and the `if` and `uses` of each of its jobs (digest_of) differs from WORKFLOWS: any change
  of an event, activity type, branch, path, cron, input, job condition or call fails until its cells are reviewed and
  its digest updated;
- the canonical cells contradict the YAML by the rules of the labels above (check_entry);
- the runtime cell is not mm:ss of the mean of the file's counted samples (rounded to the nearest second, half up), or
  not `—` for a file without a counted sample;
- anything but the table is in the file;
- a check of .agent/ci.json has no row `[agent/<name>](../.agent/ci.json)` or no PLATFORM_CHECKS entry, a row or entry
  names no check, the kind of an entry differs from the file, its cells differ from the controller's start rule
  (platform_labels), or its runtime is not the mean of its PLATFORM_SAMPLES (`—` without a sample).

The live settings below are no part of the repository and were read from the GitHub REST API (GET /repos/DFXswiss/agent
and GET /repos/DFXswiss/agent/actions/workflows). The registrations of the six former canceller workflows
(ci-cancel-<target>.yml) belong to the files of the same names again, the links of the canceller's chain, which run
only when called (ADR-957, addendum "One canceller row"). No GitHub-managed workflow without a file ran.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from fnmatch import fnmatchcase
from typing import Any

REPOSITORY = "DFXswiss/agent"
DEFAULT_BRANCH = "develop"
BRANCHES = ("main", "staging", "develop")
DISABLED = frozenset({"agent-core-dev.yaml", "agent-core-prd.yaml"})
# The branches whose merge queue is on (ADR-1458, ADR-1471): none. GET /repos/DFXswiss/agent/rules/branches/develop
# named no merge_queue rule on 2026-12-17, and no run of the event merge_group is in the measured samples.
MERGE_QUEUE: frozenset[str] = frozenset()
NONE = "—"

# Measurements. Method: GitHub Actions REST API, cutoff 2026-12-17T22:14:17Z. Per workflow
# GET /repos/DFXswiss/agent/actions/workflows/<file>/runs?status=success&per_page=100&created=2026-11-18..<cutoff>; of
# these the most recent up to 20 runs with run_attempt = 1 (re-runs excluded) whose successful jobs have a positive
# active time. Per run GET /actions/runs/<id>/jobs?per_page=100; the active time of a run is the length of the union of
# the start-to-end intervals of its successful jobs, so queue time and gaps between jobs are not counted and parallel
# jobs are not counted twice. Cancelled, failed and all-skipped runs do not count.
# SAMPLES lists every such run as (run id, event, active seconds). A run counts only when its event is a trigger of the
# file today (counted()): runs of a trigger the file no longer has (the pull_request and push runs of
# platform-runner.yml and platform-web.yml) measured another workflow. The mean is the arithmetic mean of the counted
# runs; a file without a counted run shows `—`. A workflow without a sample (disabled, never run successfully in the
# period, a canceller or a reusable workflow that ran only inside its callers) has no entry.
# Reproduce: repeat the queries with the same filters and cutoff; later runs change the sample, so a new measurement
# replaces a whole entry here, and the table cell follows. Limits: the sample is small for workflows that run rarely
# (n below 20), runner speed varies between runs, a run's work depends on its change, and a reusable workflow's own
# runs are manual starts, not the runs inside its callers, so the mean is no limit and no estimate of one run.
# A sample shows the work and the limits of its day. The two of platform-static.yml above 120 s (127 s and 129 s) were
# measured before ADR-1998 (2026-12-22) and before its limit was 2 minutes on every event (the amendment of 2026-12-24),
# so they are no evidence about that limit; since the amendment on runners of their own the limit of every light job is
# 10 minutes, a safety net against a hung job, and tests/platform/test_ci_budget.py holds the budget by measurement.
# Those of platform-release-gate.yml (mean 00:09) are older than its checkout and its heavy results check (ADR-2559):
# to be measured again after its first runs with them.
CUTOFF = "2026-12-17T22:14:17Z"
SAMPLES: dict[str, tuple[tuple[int, str, int], ...]] = {
    "auto-release-pr.yaml": (
        (50168041850, "push", 4),
        (50167990704, "push", 6),
        (50167948433, "push", 6),
        (50167869448, "push", 10),
        (50166673723, "push", 6),
        (50166610287, "push", 5),
        (50166240299, "push", 4),
        (50166200569, "push", 8),
        (50166156290, "push", 5),
        (50166056949, "push", 6),
        (50165965296, "push", 4),
        (50164525860, "push", 5),
        (50164483268, "push", 8),
        (50164445949, "push", 10),
        (50162867618, "push", 4),
        (50162632032, "push", 7),
        (50162525434, "push", 12),
        (50162209331, "push", 6),
        (50162119935, "push", 5),
        (50162046259, "push", 6),
    ),
    "ci-after-review-1.yml": (
        (50167785138, "issue_comment", 5),
        (50167674381, "issue_comment", 5),
        (50167539674, "issue_comment", 9),
        (50166935694, "issue_comment", 5),
        (50166587867, "issue_comment", 7),
        (50165840421, "issue_comment", 6),
        (50165518721, "issue_comment", 8),
        (50165431974, "issue_comment", 6),
        (50164528382, "issue_comment", 6),
        (50164246942, "issue_comment", 6),
        (50164124754, "issue_comment", 6),
        (50164089668, "issue_comment", 10),
        (50164065725, "issue_comment", 7),
        (50163030190, "issue_comment", 3),
        (50162656210, "issue_comment", 4),
        (50162104792, "issue_comment", 6),
        (50161883897, "issue_comment", 8),
        (50160889353, "issue_comment", 9),
        (50160356389, "issue_comment", 8),
        (50159819488, "issue_comment", 7),
    ),
    "platform-guest-linux.yml": (
        (49448085324, "workflow_dispatch", 298),
        (49437495285, "workflow_dispatch", 279),
        (49412675717, "workflow_dispatch", 365),
        (49386399196, "workflow_dispatch", 383),
        (49344553322, "workflow_dispatch", 360),
        (49330942397, "workflow_dispatch", 323),
        (49325736681, "workflow_dispatch", 381),
        (49292021302, "workflow_dispatch", 360),
        (49278763644, "workflow_dispatch", 348),
        (49263540802, "workflow_dispatch", 281),
        (49263515444, "workflow_dispatch", 321),
        (49248113468, "workflow_dispatch", 302),
    ),
    "platform-pr-check.yml": (
        (50164548369, "workflow_dispatch", 365),
        (50160507231, "push", 369),
        (50159841303, "workflow_dispatch", 259),
        (50159478967, "workflow_dispatch", 246),
        (50159233306, "workflow_dispatch", 215),
        (50153225080, "workflow_dispatch", 239),
        (50150495202, "workflow_dispatch", 315),
        (50150269380, "workflow_dispatch", 300),
        (50150174835, "workflow_dispatch", 208),
        (50149841909, "workflow_dispatch", 216),
        (50149585140, "workflow_dispatch", 240),
        (50149189820, "push", 379),
        (50149174127, "workflow_dispatch", 158),
        (50146834746, "workflow_dispatch", 229),
        (50144434695, "workflow_dispatch", 235),
        (50144305173, "workflow_dispatch", 264),
        (50143927615, "workflow_dispatch", 327),
        (50143633208, "workflow_dispatch", 188),
        (50143197485, "workflow_dispatch", 241),
        (50142602244, "workflow_dispatch", 359),
    ),
    "platform-release-gate.yml": (
        (50164277637, "pull_request", 17),
        (50163386105, "workflow_run", 84),
        (50163276281, "workflow_run", 29),
        (50162992622, "workflow_run", 26),
        (50162913295, "workflow_run", 7),
        (50162878393, "pull_request", 4),
        (50162875541, "workflow_run", 5),
        (50162876605, "workflow_run", 5),
        (50137765943, "schedule", 20),
        (50135464563, "workflow_run", 15),
        (50134725174, "workflow_run", 31),
        (50134306019, "workflow_run", 9),
        (50134306799, "workflow_run", 127),
        (50134295664, "workflow_run", 15),
        (50134295346, "workflow_run", 7),
        (50105619477, "workflow_run", 15),
        (50105039006, "workflow_run", 110),
        (50104778039, "workflow_run", 10),
        (50104734160, "workflow_run", 5),
        (50104689569, "pull_request", 7),
    ),
    "platform-release-source.yml": (
        (50168054779, "pull_request", 16),
        (50167880125, "pull_request", 21),
        (50166683706, "pull_request", 16),
        (50166248997, "pull_request", 20),
        (50166068514, "pull_request", 15),
        (50165972246, "pull_request", 19),
        (50164533566, "pull_request", 17),
        (50164277556, "pull_request", 17),
        (50162878311, "pull_request", 17),
        (50162803771, "pull_request", 18),
        (50161875279, "pull_request", 16),
        (50160520012, "pull_request", 17),
        (50149201550, "pull_request", 16),
        (50148797555, "pull_request", 16),
        (50147601389, "pull_request", 22),
        (50134232927, "pull_request", 25),
        (50109618749, "pull_request", 16),
        (50104688780, "pull_request", 16),
        (50104592553, "pull_request", 16),
        (50103106487, "pull_request", 18),
    ),
    "platform-runner.yml": (
        (48389542297, "pull_request", 15),
        (48386485131, "pull_request", 16),
        (48384873333, "pull_request", 24),
        (48384618706, "pull_request", 21),
        (48384187336, "pull_request", 16),
        (48383776654, "pull_request", 19),
        (48383553962, "pull_request", 22),
        (48383403451, "pull_request", 25),
        (48383359268, "pull_request", 22),
        (48382787242, "pull_request", 18),
        (48382232593, "pull_request", 20),
        (48381526309, "pull_request", 17),
        (48381346947, "pull_request", 11),
        (48380976778, "pull_request", 13),
        (48380812757, "pull_request", 78),
        (48380622943, "pull_request", 19),
        (48380591403, "pull_request", 10),
        (48377637694, "pull_request", 25),
        (48376926133, "pull_request", 21),
        (48371783794, "pull_request", 24),
    ),
    "platform-static.yml": (
        (50165864488, "workflow_dispatch", 87),
        (50165560094, "workflow_dispatch", 84),
        (50164525904, "push", 94),
        (50164345088, "push", 69),
        (50162867427, "push", 88),
        (50162767322, "push", 111),
        (50161914320, "workflow_dispatch", 127),
        (50160918347, "workflow_dispatch", 93),
        (50160506180, "push", 105),
        (50160400758, "workflow_dispatch", 110),
        (50159238980, "workflow_dispatch", 79),
        (50154401755, "workflow_dispatch", 69),
        (50150501554, "workflow_dispatch", 93),
        (50150275645, "workflow_dispatch", 74),
        (50150180925, "workflow_dispatch", 84),
        (50149847175, "workflow_dispatch", 100),
        (50149606669, "workflow_dispatch", 70),
        (50149591469, "workflow_dispatch", 99),
        (50149189818, "push", 129),
        (50147591854, "push", 69),
    ),
    "platform-web.yml": (
        (50103357923, "workflow_dispatch", 407),
        (49758852202, "workflow_dispatch", 399),
        (49655498350, "workflow_dispatch", 464),
        (48816075489, "workflow_dispatch", 296),
        (48798180120, "workflow_dispatch", 320),
        (48779662508, "workflow_dispatch", 279),
        (48750642813, "workflow_dispatch", 402),
        (48750623082, "workflow_dispatch", 377),
        (48750603055, "workflow_dispatch", 332),
        (48750582803, "workflow_dispatch", 408),
        (48750561716, "workflow_dispatch", 331),
        (48680884023, "workflow_dispatch", 393),
        (48672695013, "workflow_dispatch", 293),
        (48672677111, "workflow_dispatch", 257),
        (48550449125, "pull_request", 330),
        (48550437291, "push", 424),
        (48549619660, "pull_request", 274),
        (48547872836, "pull_request", 287),
        (48547652658, "pull_request", 285),
        (48542964247, "pull_request", 395),
    ),
    "test.yml": (
        (50163255370, "workflow_dispatch", 294),
        (50134461865, "workflow_dispatch", 266),
        (50105138278, "workflow_dispatch", 332),
        (50103220785, "workflow_dispatch", 303),
        (50096293103, "workflow_dispatch", 318),
        (50021884220, "workflow_dispatch", 287),
        (49953421980, "workflow_dispatch", 286),
        (49758843879, "workflow_dispatch", 475),
        (49448081768, "workflow_dispatch", 270),
        (49437491310, "workflow_dispatch", 230),
        (49425625213, "workflow_dispatch", 324),
        (49412671086, "workflow_dispatch", 329),
        (49386375043, "workflow_dispatch", 329),
        (49365199907, "workflow_dispatch", 626),
        (49330933751, "workflow_dispatch", 675),
        (49325730081, "workflow_dispatch", 335),
        (49292015069, "workflow_dispatch", 281),
        (49270384650, "workflow_dispatch", 319),
        (49263555373, "workflow_dispatch", 311),
        (49263535441, "workflow_dispatch", 309),
    ),
}
# n per file: the number of its SAMPLES runs that count (counted(): the event is a trigger of the file today), which
# may be below the number of recorded runs (platform-runner.yml: 0 of 20, platform-web.yml: 14 of 20).
SAMPLE_COUNTS = {
    "auto-release-pr.yaml": 20,
    "ci-after-review-1.yml": 20,
    "platform-guest-linux.yml": 12,
    "platform-pr-check.yml": 20,
    "platform-release-gate.yml": 3,
    "platform-release-source.yml": 20,
    "platform-runner.yml": 0,
    "platform-static.yml": 20,
    "platform-web.yml": 14,
    "test.yml": 20,
}

# GitHub-managed workflows without a file that run today: the workflow cell and the branch cells of their row.
DYNAMIC: dict[str, dict[str, str]] = {}

# Dispatches of one workflow file by another (dispatcher, target, branch): the release automation starts
# the release source check on the head branch of each release pull request it opens, develop for the one into staging
# and staging for the one into main (ADR-943, addendum), and for the latter the release gate (ADR-1821, amendment of
# 2026-12-28). The release gate starts no workflow (default CI budget, ADR-1065 section 11).
DISPATCHES = (
    ("auto-release-pr.yaml", "platform-release-source.yml", "develop"),
    ("auto-release-pr.yaml", "platform-release-source.yml", "staging"),
    ("auto-release-pr.yaml", "platform-release-gate.yml", "staging"),
)


def _cells(main: str, staging: str, develop: str) -> dict[str, str]:
    return {"main": main, "staging": staging, "develop": develop}


OFF = _cells(NONE, NONE, NONE)
# the heavy suites start only by hand (ADR-2559): no automatic cell
SUITE = OFF

# The canonical branch cells and the digest (digest_of) of every workflow file.
WORKFLOWS: dict[str, dict[str, str]] = {
    "agent-core-dev.yaml": {**OFF, "digest": "7224d6ff2d9e6ffb"},
    "agent-core-prd.yaml": {**OFF, "digest": "8f195b3f01cc9445"},
    "auto-release-pr.yaml": {**_cells(NONE, "push", "push"), "digest": "e906e27bf403b756"},
    "ci-after-review-1.yml": {**_cells(NONE, NONE, "PR after Review 1"), "digest": "97a687de895b088c"},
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
    "platform-runner.yml": {**SUITE, "digest": "af6478fba7e7c8f4"},
    "platform-static.yml": {**_cells("push", "push", "push + PR after Review 1"), "digest": "828e034239b08d7e"},
    "platform-web-e2e.yml": {**SUITE, "digest": "1947ff1e3026ad83"},
    "platform-web.yml": {**SUITE, "digest": "bef5403e4d5dc3f9"},
    "test.yml": {**SUITE, "digest": "5a60b069240cb41d"},
}

# The checks of the platform CI (.agent/ci.json, run by the CI controller of agent.dfx.swiss) are no GitHub Actions
# workflows: each has a row of its own, named by its commit status `agent/<name>` and linked to .agent/ci.json. While
# the controller serves this repository, its start rule (docs/platform/runbooks/ci-controller.md sections 10 and 11)
# starts a light check on a pull request into develop once its Review 1 comment exists and at once on the release pull
# requests of the release rules develop>staging and staging>main; a heavy check starts only by hand, except on the
# head of a release rule staging>main, where the controller starts it by itself (ADR-1929) and which this repository
# never gets (ADR-2559). PLATFORM_CI says
# whether the controller serves the repository: no. Its switch is an entry in the controller's configuration, no part
# of the repository; on 2026-12-17 no commit status agent/* stood on the current head of any of the 100 most recently
# updated pull requests (state all), nor on f1987cbe (a head with Review 1 whose light workflows ran), develop
# eb86f415 or staging 5fe29e31.
PLATFORM_CI = False
CI_JSON_LINK = "../.agent/ci.json"
# Measurements of the platform checks. Method: GitHub REST API, cutoff 2026-12-17T23:39:47Z: the 100 most recently
# updated pull requests (state all), the commit statuses of each one's current head, per pull request and check the
# latest successful status agent/<check> with a positive "passed in" duration, of these the most recent up to 20 per
# check. A sample is (created_at, context, seconds, pull request number, base branch, status id). There was none, so
# every platform runtime is `—`.
PLATFORM_CUTOFF = "2026-12-17T23:39:47Z"
PLATFORM_SAMPLES: dict[str, tuple[tuple[str, str, int, int, str, int], ...]] = {}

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


def format_mean(seconds: float) -> str:
    """mm:ss of `seconds`, rounded to the nearest second, half up."""
    whole = math.floor(seconds + 0.5)
    return f"{whole // 60:02d}:{whole % 60:02d}"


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


def counted(file: str, doc: dict[Any, Any], samples: dict[str, tuple[tuple[int, str, int], ...]]) -> list[int]:
    """The active seconds of the runs of `file` whose event is a trigger of the file today (not workflow_call)."""
    events = set(events_of(doc)) - {"workflow_call"}
    return [seconds for _, event, seconds in samples.get(file, ()) if event in events]


def jobs_of(doc: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    return {name: job or {} for name, job in (doc.get("jobs") or {}).items()}


def digest_of(doc: dict[Any, Any]) -> str:
    """SHA-256 (first 16 hex digits) of the canonical JSON of `on` and the `if` and `uses` of every job."""
    jobs = {name: {"if": job.get("if"), "uses": job.get("uses")} for name, job in jobs_of(doc).items()}
    text = json.dumps({"on": triggers(doc), "jobs": jobs}, sort_keys=True, ensure_ascii=False, default=str)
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


def _branch_holds(condition: Any, branch: str) -> bool:
    """A job condition that names refs/heads/<x> holds for `branch` only when it names that branch."""
    named = re.findall(r"github\.ref == 'refs/heads/([^']+)'", str(condition or ""))
    return not named or branch in named


def _branch_labels(on: dict[str, Any], conditions: str, branch: str, merge_queue: frozenset[str]) -> set[str]:
    """The labels of the triggers that name a branch: push, pull_request and merge_group."""
    labels: set[str] = set()
    if "push" in on and matches(on["push"], branch):
        labels.add("push")
    if "pull_request" in on and matches(on["pull_request"], branch):
        release = re.search(rf"github\.head_ref == '[^']+' && github\.base_ref == '{re.escape(branch)}'", conditions)
        labels.add("release PR" if release else "PR")
    if "merge_group" in on and branch in merge_queue and matches(on["merge_group"], branch):
        labels.add("merge queue")
    return labels


def _default_branch_labels(on: dict[str, Any], conditions: str) -> set[str]:
    """The labels of the develop cell from the events GitHub takes from the default branch's file, and of the gate."""
    inputs = (on.get("workflow_dispatch") or {}).get("inputs") or {}
    gate = "First review with " in conditions or "head" in inputs
    events = {"schedule": "schedule", "workflow_run": "CI run"} | ({} if gate else {"issue_comment": "comment"})
    return {label for event, label in events.items() if event in on} | ({"PR after Review 1"} if gate else set())


def expected_labels(
    file: str,
    files: dict[str, Any],
    branch: str,
    *,
    disabled: frozenset[str] = DISABLED,
    merge_queue: frozenset[str] = MERGE_QUEUE,
    dispatches: tuple[tuple[str, str, str], ...] = DISPATCHES,
    seen: frozenset[str] = frozenset(),
) -> set[str]:
    """The labels the YAML gives a branch cell, by the rules of the module docstring."""
    doc = files[file]
    if file in disabled or is_manual_only(doc) or is_canceller(doc, files) or other_repository(doc):
        return set()
    on = events_of(doc)
    conditions = "\n".join(str(job.get("if")) for job in jobs_of(doc).values())
    labels = _branch_labels(on, conditions, branch, merge_queue)
    if "workflow_dispatch" in on and (file, branch) in {(target, on_branch) for _, target, on_branch in dispatches}:
        labels.add("CI dispatch")
    if branch == DEFAULT_BRANCH:
        labels |= _default_branch_labels(on, conditions)
    if "workflow_call" not in on:
        return labels
    settings: dict[str, Any] = {"disabled": disabled, "merge_queue": merge_queue, "dispatches": dispatches}
    for caller, caller_doc in sorted(files.items()):
        calls = [job for job in jobs_of(caller_doc).values() if called_file(job) == file]
        if caller not in seen | {file} and any(_branch_holds(job.get("if"), branch) for job in calls):
            labels |= expected_labels(caller, files, branch, **settings, seen=seen | {file, caller})
    return labels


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
            f"{file}: triggers, job conditions or calls changed (digest {actual}); review its cells and digest"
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


def platform_labels(kind: str, branch: str, *, on: bool = PLATFORM_CI) -> set[str]:
    """The labels of a check of .agent/ci.json for a branch cell, by the controller's start rule (PLATFORM_CHECKS)."""
    if not on or kind != "light":
        return set()
    return {"PR after Review 1"} if branch == DEFAULT_BRANCH else {"release PR"}


def check_platform(ci: dict[str, Any], platform: dict[str, dict[str, str]], *, on: bool = PLATFORM_CI) -> list[str]:
    """The errors of PLATFORM_CHECKS against .agent/ci.json: a missing or extra check, a changed kind, a wrong cell."""
    kinds = {f"agent/{check['name']}": check.get("kind", "heavy") for check in ci.get("checks", [])}
    errors = [f"PLATFORM_CHECKS entry {key} has no check in .agent/ci.json" for key in platform if key not in kinds]
    for key, kind in kinds.items():
        entry = platform.get(key)
        if entry is None:
            errors.append(f"PLATFORM_CHECKS has no entry for {key} of .agent/ci.json")
            continue
        if entry["kind"] != kind:
            errors.append(f"{key}: kind {kind} in .agent/ci.json, {entry['kind']} in PLATFORM_CHECKS; review its cells")
        for branch in BRANCHES:
            want = " + ".join(sorted(platform_labels(kind, branch, on=on))) or NONE
            if entry[branch] != want:
                errors.append(f'{key} {branch}: the controller gives "{want}", the cell "{entry[branch]}"')
    return errors


def check_platform_samples(
    samples: dict[str, tuple[tuple[str, str, int, int, str, int], ...]], platform: dict[str, dict[str, str]]
) -> list[str]:
    """The errors of PLATFORM_SAMPLES: an unknown check, more than 20 samples, an invalid or repeated sample."""
    errors = []
    for key, runs in samples.items():
        if key not in platform:
            errors.append(f"platform samples for {key}, which is no check of PLATFORM_CHECKS")
        if not 0 < len(runs) <= 20 or any(
            not (
                isinstance(created, str)
                and context == key
                and isinstance(seconds, int)
                and seconds > 0
                and number > 0
                and base in BRANCHES
                and status > 0
            )
            for created, context, seconds, number, base, status in runs
        ):
            errors.append(f"invalid platform samples for {key}")
        elif len({run[5] for run in runs}) != len(runs):
            errors.append(f"a status repeats in the platform samples for {key}")
    return errors


def check_table(
    md: str,
    files: dict[str, Any],
    *,
    samples: dict[str, tuple[tuple[int, str, int], ...]] | None = None,
    counts: dict[str, int] | None = None,
    dynamic: dict[str, dict[str, str]] | None = None,
    workflows: dict[str, dict[str, str]] | None = None,
    ci: dict[str, Any] | None = None,
    platform: dict[str, dict[str, str]] | None = None,
    platform_samples: dict[str, tuple[tuple[str, str, int, int, str, int], ...]] | None = None,
    platform_ci: bool = PLATFORM_CI,
    **settings: Any,
) -> list[str]:
    """Every error of the table `md` against `files` ({file name: parsed YAML} of .github/workflows) and `ci` (the
    parsed .agent/ci.json; without it the table holds no platform check)."""
    samples = SAMPLES if samples is None else samples
    counts = SAMPLE_COUNTS if counts is None else counts
    dynamic = DYNAMIC if dynamic is None else dynamic
    workflows = WORKFLOWS if workflows is None else workflows
    platform = ({} if ci is None else PLATFORM_CHECKS) if platform is None else platform
    platform_samples = PLATFORM_SAMPLES if platform_samples is None else platform_samples
    # A platform check is a row without a workflow file, like a GitHub-managed workflow: its samples count every run.
    entries = {**dynamic, **platform}
    measured = {**samples, **{key: tuple((s[5], s[4], s[2]) for s in runs) for key, runs in platform_samples.items()}}
    rows, errors = parse_table(md)
    seen: set[str] = set()
    for number, row in rows:
        at = f"line {number}"
        errors.extend(_check_row(at, row, files, samples=measured, dynamic=entries, workflows=workflows, seen=seen))
    errors.extend(f"missing row for {key}" for key in platform if key not in seen)
    errors.extend(check_platform({"checks": []} if ci is None else ci, platform, on=platform_ci))
    errors.extend(check_platform_samples(platform_samples, platform))
    for file in files:
        if file not in seen:
            errors.append(f"missing row for {file}")
        if file in workflows:
            errors.extend(check_entry(file, files, workflows[file], **settings))
    errors.extend(f"missing row for {file}" for file in dynamic if file not in seen)
    errors.extend(f"WORKFLOWS entry {file} has no file" for file in workflows if file not in files)
    for file, runs in samples.items():
        errors.extend(_check_samples(file, runs, files, dynamic, counts))
    errors.extend(f"sample count for {file}, which has no samples" for file in counts if file not in samples)
    return errors


def _check_row(
    at: str,
    row: list[str],
    files: dict[str, Any],
    *,
    samples: dict[str, tuple[tuple[int, str, int], ...]],
    dynamic: dict[str, dict[str, str]],
    workflows: dict[str, dict[str, str]],
    seen: set[str],
) -> list[str]:
    """The errors of one table row; adds the files it names to `seen`."""
    if len(row) != len(HEADER):
        return [f"{at}: {len(row)} cells, expected {len(HEADER)}"]
    workflow_cell, *branch_cells, mean_cell = row
    linked, error = files_of(workflow_cell, dynamic)
    if error:
        return [f"{at}: {error}"]
    errors = []
    for file in linked:
        if file in seen:
            errors.append(f"{at}: {file} is in two rows")
            continue
        seen.add(file)
        if file not in dynamic and file not in files:
            errors.append(f"{at}: {file} is no file under .github/workflows and no check of .agent/ci.json")
            continue
        entry = dynamic[file] if file in dynamic else workflows.get(file)
        if entry is None:
            errors.append(f"{at}: WORKFLOWS has no entry for {file}")
        else:
            errors.extend(
                f"{at}: {branch} of {file} must be: {entry[branch]}"
                for branch, cell in zip(BRANCHES, branch_cells, strict=True)
                if cell != entry[branch]
            )
        seconds = seconds_of(file, files, samples.get(file, ()))
        want = format_mean(sum(seconds) / len(seconds)) if seconds else NONE
        if mean_cell != want:
            errors.append(f"{at}: {file} must show {want} as measured, not {mean_cell}")
    return errors


def _check_samples(
    file: str,
    runs: tuple[tuple[int, str, int], ...],
    files: dict[str, Any],
    dynamic: dict[str, dict[str, str]],
    counts: dict[str, int],
) -> list[str]:
    """The errors of the samples of one workflow and of its recorded count."""
    errors = []
    if file not in files and file not in dynamic:
        errors.append(f"samples for {file}, which is no workflow")
    elif file in files and is_canceller(files[file], files):
        errors.append(f"samples for {file}, whose jobs only skip")
    if not runs or any(
        not (isinstance(run_id, int) and run_id > 0 and isinstance(event, str) and event and seconds > 0)
        for run_id, event, seconds in runs
    ):
        errors.append(f"invalid samples for {file}")
    elif len({run_id for run_id, _, _ in runs}) != len(runs):
        errors.append(f"a run repeats in the samples for {file}")
    n = len(seconds_of(file, files, runs))
    if counts.get(file) != n:
        errors.append(f"sample count of {file} must be {n}, not {counts.get(file)}")
    return errors


def seconds_of(file: str, files: dict[str, Any], runs: tuple[tuple[int, str, int], ...]) -> list[int]:
    """The counted seconds of `runs`: by today's triggers for a file, every run for a GitHub-managed workflow."""
    if file in files:
        return counted(file, files[file], {file: runs})
    return [seconds for _, _, seconds in runs]
