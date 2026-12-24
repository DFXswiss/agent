"""The commit statuses of dispatched runs (ADR-2111), shared by tests/platform/test_dispatch_status.py and
tests/platform/test_ci_start_rule.py.

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so every job of a light
workflow and every heavy suite reports a dispatched run as a commit status: the step `start` posts `pending`, the step
`final` the job's result, the step `cancel` of a job before a suite's aggregator posts `error` when the run is
cancelled, and the step `not_run` of the job `cancelled` after the aggregator posts the same `error` when the
aggregator ended `skipped` or `cancelled` (ADR-2111, amendment of 2026-12-23). Each step is pinned whole here; only its
context, its `RESULT`, the input `head` of a light workflow, the input `commit` of a heavy suite, a
`working-directory` (in a job whose default directory does not exist before the checkout) and the condition of the step
`not_run` (`not_run_condition`) differ.
"""

from __future__ import annotations

from typing import Any

STATUS_RUN = "\n".join(
    [
        "# ADR-2111: every value reaches this script through env; the description is fixed words only",
        'case "$RESULT" in',
        "  pending) state=pending description=running ;;",
        "  success) state=success description=passed ;;",
        "  failure) state=failure description=failed ;;",
        "  cancelled) state=error description=cancelled ;;",
        '  *) state=error description="unknown result" ;;',
        "esac",
        'sha="$COMMIT"',
        'if [[ "$HEAD_INPUT" =~ ^[0-9a-f]{40}$ ]]; then sha="$HEAD_INPUT"; fi',
        'url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"',
        "for try in 1 2 3; do",
        '  if gh api -X POST "repos/$GITHUB_REPOSITORY/statuses/$sha" -f state="$state" -f context="$CONTEXT" \\',
        '    -f description="$description" -f target_url="$url" > /dev/null; then',
        "    exit 0",
        "  fi",
        '  if [ "$try" -lt 3 ]; then sleep 2; fi',
        "done",
        'if [ "$state" = pending ]; then',
        '  echo "::warning::the commit status ${CONTEXT} (${state}) was not posted"',
        "  exit 0",
        "fi",
        'echo "::error::the commit status ${CONTEXT} (${state}) was not posted; the head may keep a pending status"',
        "exit 1",
        "",
    ]
)
"""The one script of every status step, the same text in every file: the state and description from the job's result
(fixed words), the head input of a light workflow when it is a full lower-case SHA (else the run's commit), the run's
link, three tries two seconds apart; a `pending` that is not posted only warns, any other result fails the step."""

DISPATCH = "github.event_name == 'workflow_dispatch'"
STEPS = {
    "start": ("Report the dispatched run as a commit status", DISPATCH, "pending"),
    "cancel": ("Report the cancelled run as a commit status", f"cancelled() && {DISPATCH}", "cancelled"),
    "final": (
        "Report the result of the dispatched run as a commit status",
        f"always() && {DISPATCH}",
        "${{ job.status }}",
    ),
}
"""The three status steps by kind: name, condition and `RESULT`. Each holds `github.event_name == 'workflow_dispatch'`,
so a push or merge queue run posts nothing (in a called run the event is the caller's,
the dispatch of `heavy-results.yml`)."""

PERMISSIONS = {"contents": "read", "statuses": "write"}
"""The job permissions of every job that posts a status, and of every job that calls a suite that does."""

LIGHT_CONTEXTS = {
    ("platform-pr-check.yml", "check"): "platform-pr-check / check (workflow_dispatch)",
    ("platform-static.yml", "static"): "platform-static / static (workflow_dispatch)",
}
"""The context of each light job; the gate posts the same one right before its dispatch."""

GATE_CONTEXTS = {name: context for (name, _job), context in LIGHT_CONTEXTS.items()}
"""The context the gate posts per light workflow file: the one its job posts."""

HEAVY_STEPS: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "test.yml": {
        "shard": ("test (workflow_dispatch)", ("start", "cancel")),
        "timing": ("test (workflow_dispatch)", ("start", "cancel")),
        "pytest": ("test (workflow_dispatch)", ("final",)),
        "cancelled": ("test (workflow_dispatch)", ("not_run",)),
    },
    "platform-runner.yml": {
        "plan": ("platform-runner (workflow_dispatch)", ("start", "cancel")),
        "runner": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "realhub": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "timing": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "combine": ("platform-runner (workflow_dispatch)", ("final",)),
        "cancelled": ("platform-runner (workflow_dispatch)", ("not_run",)),
    },
    "platform-guest-linux.yml": {
        "guest-linux": ("platform-guest-linux / guest-linux (workflow_dispatch)", ("start", "final")),
        "linux-root": ("platform-guest-linux / linux-root (workflow_dispatch)", ("start", "final")),
    },
    "platform-web.yml": {
        "web": ("platform-web / web (workflow_dispatch)", ("start", "final")),
        "vitest": ("platform-web / vitest (workflow_dispatch)", ("start", "final")),
        "e2e-static": ("platform-web / e2e static (workflow_dispatch)", ("start", "final")),
    },
    "platform-web-e2e.yml": {
        "vitest": ("platform-web-e2e (workflow_dispatch)", ("start", "cancel")),
        "shard": ("platform-web-e2e (workflow_dispatch)", ("start", "cancel")),
        "merge": ("platform-web-e2e (workflow_dispatch)", ("final",)),
        "cancelled": ("platform-web-e2e (workflow_dispatch)", ("not_run",)),
    },
}
"""Each heavy suite's jobs with their context and status steps: a suite with an aggregator (`pytest`, `combine`,
`merge`, which runs unless the run was cancelled and fails when a job before it did not pass) has one context, posted
`pending` by its first jobs and set by the aggregator; each job before the aggregator posts `error` when the run is
cancelled, and the job `cancelled` after the aggregator posts it when the run was cancelled before the aggregator
started (`CANCELLED_JOB`). `platform-web` and `platform-guest-linux` have no aggregator, so each of their jobs has a
context of its own. A `start` step is a job's first step and a `cancel`, `final` or `not_run` step its last."""

CALLERS = {
    ("platform-runner.yml", "guest-linux"): "./.github/workflows/platform-guest-linux.yml",
}
"""Jobs of a heavy suite that call a suite: they grant `PERMISSIONS`, since a called workflow gets no more."""


AGGREGATORS = {"test.yml": "pytest", "platform-runner.yml": "combine", "platform-web-e2e.yml": "merge"}
"""The aggregator of each heavy suite that has one: it runs only when the run was not cancelled (`!cancelled()`)."""

CANCELLED_JOB = "cancelled"
"""The last job of a suite with an aggregator (ADR-2111, amendment of 2026-12-23). A run cancelled after every job
before the aggregator ended but before the aggregator started skips the aggregator, and no job of the suite runs any
more to post its `cancel` step, so the `pending` its first jobs posted would stay on the head until a new run. This job
needs the aggregator and runs in every dispatched run (`always()`), also a cancelled one, so it never stands skipped
next to a passed suite. Its one step (kind `not_run`) is the `cancel` step with another condition: the aggregator
ended `skipped` or `cancelled` - skipped when the run was cancelled before GitHub queued it (its one condition is
`!cancelled()`), cancelled when the run was cancelled while it was queued or running (a running aggregator posts the
same `error` itself, so a second post changes nothing). A job that starts after the cancel does not see it in
`cancelled()`, since that function reads the job's own status;
the aggregator's result is set before this job starts. It covers a suite's own run and the run
`heavy-results.yml` calls alike."""


def not_run_condition(name: str) -> str:
    """The condition of the step of kind `not_run` in the suite file `name`: its aggregator ended without running to its
    result, `skipped` or `cancelled`."""
    result = f"needs.{AGGREGATORS[name]}.result"
    return f"({result} == 'skipped' || {result} == 'cancelled') && {DISPATCH}"


def heavy_step(name: str, job_name: str, kind: str, *, workdir: bool = False) -> dict[str, Any]:
    """The exact status step of `kind` of the job `job_name` of the heavy suite file `name`: kind `not_run` is the
    `cancel` step on the condition `not_run_condition`."""
    context = HEAVY_STEPS[name][job_name][0]
    if kind != "not_run":
        return status_step(kind, context, workdir=workdir, called=True)
    step = status_step("cancel", context, workdir=workdir, called=True)
    return {**step, "if": not_run_condition(name)}


def cancelled_job(name: str) -> dict[str, Any]:
    """The job `CANCELLED_JOB` of the heavy suite file `name`, as the YAML loads it."""
    return {
        "name": "cancelled run",
        "needs": [AGGREGATORS[name]],
        "if": f"${{{{ always() && {DISPATCH} }}}}",
        "runs-on": "ubuntu-latest",
        "permissions": dict(PERMISSIONS),
        "timeout-minutes": 2,
        "steps": [heavy_step(name, CANCELLED_JOB, "not_run")],
    }


RELEASE_SOURCE = ("platform-release-source.yml", "source")
"""The release source check, dispatched by the release automation on the head branch of the release pull request it
opened (ADR-943, addendum): its last step posts the result of a dispatched run as a status."""

RELEASE_SOURCE_CONTEXT = "release source branch"
"""Its context is, on purpose, the required check `release source branch` itself: GitHub does not evaluate the check run
of a dispatched run for a required check, but it does evaluate this status. It is no context of `all_contexts`, which
must stay apart from every required check."""

RELEASE_SOURCE_PERMISSIONS = {"contents": "read", "pull-requests": "read", "statuses": "write"}
"""The job permissions of the release source check: it reads the pull request's facts and posts its status."""


def release_source_final() -> dict[str, Any]:
    """The last step of the release source check: the result of a dispatched run as the status of the required check."""
    return status_step("final", RELEASE_SOURCE_CONTEXT)


def status_step(
    kind: str, context: str, *, head_input: bool = False, workdir: bool = False, called: bool = False
) -> dict[str, Any]:
    """The exact status step of `kind` for `context`, as the YAML loads it. A heavy suite (`called`) posts on the commit
    its caller names (`heavy-results.yml`), which is the one it tests, else on the run's own."""
    name, condition, result = STEPS[kind]
    step: dict[str, Any] = {"name": name, "if": condition}
    if workdir:
        step["working-directory"] = "."
    env = {"GH_TOKEN": "${{ github.token }}", "CONTEXT": context, "RESULT": result}
    if head_input:
        env["HEAD_INPUT"] = "${{ inputs.head }}"
    step["env"] = env | {"COMMIT": "${{ inputs.commit || github.sha }}" if called else "${{ github.sha }}"}
    step["run"] = STATUS_RUN
    return step


def needs_workdir(job: dict[str, Any]) -> bool:
    """A job whose default working directory is set: it may not exist before the checkout or after a failed one."""
    return bool(((job.get("defaults") or {}).get("run") or {}).get("working-directory"))


def light_final(name: str, job_name: str) -> dict[str, Any]:
    """The last step of a light job: its result as the commit status of a dispatched run."""
    return status_step("final", LIGHT_CONTEXTS[(name, job_name)], head_input=True)


def light_start(name: str, job_name: str) -> dict[str, Any]:
    """The second step of a light job, right after the fail-closed head check: `pending` for a dispatched run."""
    return status_step("start", LIGHT_CONTEXTS[(name, job_name)], head_input=True)


def all_contexts() -> frozenset[str]:
    """Every context a status step or the gate posts."""
    heavy = {context for jobs in HEAVY_STEPS.values() for context, _kinds in jobs.values()}
    return frozenset(LIGHT_CONTEXTS.values()) | frozenset(heavy)
