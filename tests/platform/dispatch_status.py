"""The commit statuses of dispatched runs (ADR-2111), shared by tests/platform/test_dispatch_status.py and
tests/platform/test_ci_start_rule.py.

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so every job of a light
workflow and every heavy suite reports a dispatched run as a commit status: the step `start` posts `pending`, the step
`final` the job's result, the step `cancel` of a job before a suite's aggregator posts `error` when the run is
cancelled, and the step `not_run` of the job `cancelled` after the aggregator posts the same `error` when the
aggregator ended `skipped` or `cancelled` (ADR-2111, amendment of 2026-12-23). Each step is pinned whole here; only its
context, its `RESULT`, the input `head` of a light workflow, the input `commit` of a heavy suite, a
`working-directory` (in a job whose default directory does not exist before the checkout), the condition of the step
`not_run` (`not_run_condition`) and that of the steps of platform-runner.yml (`suite_condition`) differ. The two steps
of each light job run `LIGHT_RUN` instead of `STATUS_RUN`, so their description says what is happening (#2526); the
heavy suites keep `STATUS_RUN`.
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

LIGHT_RUN = r"""# ADR-2111: values come through env or a read of the run; a failed read only shortens the text
sha="$COMMIT"
if [[ "$HEAD_INPUT" =~ ^[0-9a-f]{40}$ ]]; then sha="$HEAD_INPUT"; fi
url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
api="repos/$GITHUB_REPOSITORY"
jobs="$api/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT/jobs"
now=$(date -u +%s)
# the earliest start of the attempt's jobs that ran and the IDs of all its jobs; this job's ID is `OWN_JOB`
# (`job.check_run_id`, the ID the jobs API lists for this job)
read -r start ids < <(gh api "$jobs" \
  --jq '([.jobs[] | select(.conclusion != "skipped") | .started_at // empty | fromdate] | min // "none") as $s
    | "\($s) \([.jobs[].id | tostring] | join(" "))"' \
  2> /dev/null || true) || true
if ! [[ "$start" =~ ^[0-9]+$ ]] || [ "$start" -gt "$now" ]; then start=""; fi
job="${OWN_JOB:-}"
if ! [[ "$job" =~ ^[0-9]+$ ]]; then job=""; fi
case "$RESULT" in
  pending)
    state=pending description=running
    if [ -n "$start" ]; then description="running since $(date -u -d "@$start" +%H:%M) UTC"; fi
    # the usual time of a whole run of this workflow, so only for a context of this workflow's own name: the
    # context of the static checks, which take a part of the run, says no time it does not measure
    if [[ "$CONTEXT" == "${GITHUB_WORKFLOW:-none} / "* ]]; then
      file="${GITHUB_WORKFLOW_REF%%@*}"
      usual=$(gh api "$api/actions/workflows/${file##*/}/runs?event=workflow_dispatch&status=success&per_page=10" \
        --jq '[.workflow_runs[] | (.updated_at | fromdate) - (.run_started_at | fromdate)] | sort
          | if length > 0 then [(.[length / 2 | floor] / 60 | round), 1] | max else empty end' 2> /dev/null || true)
      if [[ "$usual" =~ ^[0-9]+$ ]]; then description="$description, usually about $usual min"; fi
    fi
    ;;
  success)
    state=success description=passed
    if [ -n "$start" ]; then
      took=$((now - start))
      description="passed in $((took / 60)):$(printf %02d $((took % 60)))"
    fi
    ;;
  failure)
    state=failure description=failed
    part="${FAILED_PART:-}"
    if [ -z "$part" ] && [ -n "$job" ]; then
      part=$(JOB_ID="$job" gh api "$jobs" --jq '[.jobs[] | select((.id | tostring) == $ENV.JOB_ID) | .steps[]?
        | select(.conclusion == "failure") | .name][0] // empty' 2> /dev/null || true)
    fi
    if [ -n "$part" ]; then description="failed: $part"; fi
    ;;
  cancelled)
    state=error description=cancelled
    tip=$(gh api "$api/git/ref/heads/$BRANCH" --jq .object.sha 2> /dev/null || true)
    limit=""
    read -ra list <<< "${ids:-}" || true
    for one in "${list[@]}"; do
      if [[ "$one" =~ ^[0-9]+$ ]] && [ -z "$limit" ]; then
        count=$(gh api "$api/check-runs/$one/annotations" \
          --jq '[.[] | select(.message | contains("exceeded the maximum execution time"))] | length' \
          2> /dev/null || true)
        if [[ "$count" =~ ^[1-9][0-9]*$ ]]; then limit=yes; fi
      fi
    done
    if [[ "$tip" =~ ^[0-9a-f]{40}$ ]] && [ "$tip" != "$sha" ]; then
      description="cancelled by a newer commit"
    elif [ -n "$limit" ]; then
      description="cancelled by the time limit"
    fi
    ;;
  *) state=error description="unknown result" ;;
esac
description="${description:0:140}"
for try in 1 2 3; do
  if gh api -X POST "$api/statuses/$sha" -f state="$state" -f context="$CONTEXT" \
    -f description="$description" -f target_url="$url" > /dev/null; then
    exit 0
  fi
  if [ "$try" -lt 3 ]; then sleep 2; fi
done
if [ "$state" = pending ]; then
  echo "::warning::the commit status ${CONTEXT} (${state}) was not posted"
  exit 0
fi
echo "::error::the commit status ${CONTEXT} (${state}) was not posted; the head may keep a pending status"
exit 1
"""
"""The script of the two status steps of each light workflow (#2526): the description says what is happening. The times
start at the earliest start of the attempt's jobs that ran, since the result of platform-pr-check is posted by its last
job `check`, which starts after the parts (ADR-1998, amendment on runners of their own). `pending` reads
`running since HH:MM UTC` and, only for a context that starts with the workflow's own name and ` / `
(`GITHUB_WORKFLOW`), adds `usually about N min`, the median of the last ten successful dispatched runs of the workflow,
rounded, at least 1 (the workflow's file from `GITHUB_WORKFLOW_REF` up to its first `@`, so a branch name with `@` keeps
it): that figure is the time of a whole run, so the context `platform-static / static (workflow_dispatch)` that the part
`platform` of platform-pr-check posts for its static checks (ADR-2775) names no such time and reads no runs; `success`
reads `passed in M:SS`; without a read start both say only `running` or `passed`, never a time
they could not read. `failure` names the part `FAILED_PART` the job `check` wrote, fixed words (`failed: <part>`),
else the first failed step of this job (`failed: <step>`, the attempt's job whose ID is `OWN_JOB`, GitHub's
`job.check_run_id` of this job, not a match by runner or name), never a step of another job; `cancelled` reads
`cancelled by a newer commit` when the tip of the branch (`BRANCH`, the run's `github.ref_name`) is no longer the head,
`cancelled by the time limit` when GitHub's annotation of any job of the attempt says it exceeded its maximum execution
time, else `cancelled`; it reads no limit of its own, so a change of `timeout-minutes` needs no change here. Every read
is `|| true`: a read that fails leaves the shorter text, never a failed step. The description is cut to the 140
characters GitHub keeps; the post, its three tries and the end are those of `STATUS_RUN`. The context names stay."""

LIGHT_PERMISSIONS = {"actions": "read", "checks": "read", "contents": "read", "statuses": "write"}
"""The job permissions of a light job that posts a status: `actions: read` for the reads of its own run's jobs and of
the workflow's last runs, `checks: read` for the annotations of the run's jobs, which `LIGHT_RUN` makes. A part of
platform-pr-check that posts no status has `PART_PERMISSIONS`."""

PART_PERMISSIONS = {"contents": "read"}
"""The job permissions of the part `web` of platform-pr-check: it reads the checkout and posts nothing."""

LIGHT_START_JOBS = {"platform-pr-check.yml": "platform"}
"""The job of each light workflow that posts `pending` right after its head check, one step per context of the file in
the order of `LIGHT_CONTEXTS`: in platform-pr-check the part `platform`, which runs on every event; the job `check`
after the parts posts the result of the run, and the part `platform` the result of its static checks (ADR-2775).
platform-static posts no status since ADR-2775 (`QUIET_LIGHT`)."""

QUIET_LIGHT = ("platform-static.yml", "static")
"""The light workflow that posts no status (ADR-2775): its checks run in the part `platform` of platform-pr-check, which
posts their context; its one job keeps its triggers and name for the readers of its run and ends within seconds."""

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

WHOLE_SUITE = "inputs.storage_comparison == ''"
"""What every status step of platform-runner.yml asks besides: a storage comparison runs no suite and posts no status. A
called run has no such input, and GitHub's `==` takes a missing value as equal to an empty text."""


def suite_condition(name: str, condition: str) -> str:
    """The condition of a status step of the heavy suite file `name`: `condition`, which ends with `DISPATCH`, in
    platform-runner.yml with `WHOLE_SUITE` before that end."""
    if name != "platform-runner.yml":
        return condition
    return f"{condition.removesuffix(DISPATCH)}{WHOLE_SUITE} && {DISPATCH}"


PERMISSIONS = {"contents": "read", "statuses": "write"}
"""The job permissions of every job that posts a status, and of every job that calls a suite that does."""

STATIC_CONTEXT = "platform-static / static (workflow_dispatch)"

LIGHT_CONTEXTS = {
    ("platform-pr-check.yml", "check"): "platform-pr-check / check (workflow_dispatch)",
    ("platform-pr-check.yml", "platform"): STATIC_CONTEXT,
}
"""The context of each light job that posts a result: the job `check` the run's, the part `platform` the one of its
static checks, which platform-static posted before ADR-2775 and keeps its name."""

GATE_CONTEXTS = {
    "platform-pr-check.yml": LIGHT_CONTEXTS[("platform-pr-check.yml", "check")],
    "platform-static.yml": STATIC_CONTEXT,
}
"""The context the gate names per light workflow file it dispatches. It posts one only when the workflow file at the
head names it in a line `CONTEXT: <context>` (its `reports`): platform-pr-check does; platform-static does not since
ADR-2775, so the gate posts nothing for it, and the part `platform` of platform-pr-check posts that context."""

STATIC_RESULT = (
    "${{ steps.static.outcome == 'success' && 'success' || job.status == 'cancelled' && 'cancelled' || 'failure' }}"
)
"""The `RESULT` of the last step of the part `platform`: the result of its step `static`, also when a later step fails
or the part is cancelled after it; `cancelled` when the part was cancelled before it passed; else `failure`."""

HEAVY_STEPS: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {
    "test.yml": {
        "shard": ("test (workflow_dispatch)", ("start", "cancel")),
        "pytest": ("test (workflow_dispatch)", ("final",)),
        "cancelled": ("test (workflow_dispatch)", ("not_run",)),
    },
    "platform-runner.yml": {
        "plan": ("platform-runner (workflow_dispatch)", ("start", "cancel")),
        "runner": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "realhub": ("platform-runner (workflow_dispatch)", ("cancel",)),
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
    return suite_condition(name, f"({result} == 'skipped' || {result} == 'cancelled') && {DISPATCH}")


def heavy_step(name: str, job_name: str, kind: str, *, workdir: bool = False) -> dict[str, Any]:
    """The exact status step of `kind` of the job `job_name` of the heavy suite file `name`: kind `not_run` is the
    `cancel` step on the condition `not_run_condition`."""
    context = HEAVY_STEPS[name][job_name][0]
    step = status_step("cancel" if kind == "not_run" else kind, context, workdir=workdir, called=True)
    condition = not_run_condition(name) if kind == "not_run" else suite_condition(name, step["if"])
    return {**step, "if": condition}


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

RELEASE_SOURCE_JUDGED = "steps.source.outputs.outdated != 'yes'"
"""The condition of its steps after the first two: the head it checks was not replaced by a newer one."""

RELEASE_SOURCE_FINAL = f"always() && {RELEASE_SOURCE_JUDGED} && {DISPATCH}"
"""The condition of its last step."""

RELEASE_SOURCE_OUTDATED_STEP = "Show the replaced head as not judged"
"""The name of its step for a replaced head, none of `STEPS`: it posts no result (`release_source_outdated`)."""


LISTS_STEP = "The two lists of the release gate"
"""The step of the part `platform` that posts the verdicts of the two list checks (ADR-2559, amendment of 2026-12-27) as
commit statuses of their own, on a push to develop as well: a verdict, not the result of a run, so it is none of
`STEPS`; tests/platform/test_list_checks.py runs its script."""

LISTS_CONDITION = "${{ !cancelled() && steps.static.outcome == 'success' }}"
"""Its condition: also after a failed consistency test, and never unless the static checks passed, which run only after
the fail-closed head check (ADR-902)."""

LISTS_CONTEXTS = ("heavy results check", "response times check")
"""The contexts it posts (`HEAVY` and `TIMES` of scripts/list_checks.py)."""

ROWS_CONTEXT = "heavy test rows"
"""The context the same step posts on the head of a pull request (`ROWS` of scripts/list_checks.py, ADR-3478): the check
of the rows of the heavy runs, which holds Ready and the merge and is no light check."""

RESULTS_CHECK = ("platform-heavy-results-check.yml", "check")
"""The heavy results check of develop -> staging (ADR-2559): it posts its verdict on the head of that pull request, not
the result of its own run, so its step is none of `STEPS`; tests/platform/test_release_gate.py runs its script."""

RESULTS_CHECK_PERMISSIONS = {"contents": "read", "pull-requests": "read", "statuses": "write"}
"""The job permissions of the heavy results check: it finds the pull request and posts its status."""


DEVELOP_CONTEXT = "light checks of develop"
"""The light result of a head of develop (ADR-957, addendum "Every head of develop gets its light result"): the release
automation posts it `pending` on every pushed head and on the tip, the part `platform` of platform-pr-check at the start
of each run, the job `check` its result. No ruleset requires it, and it is no context of `all_contexts`, which holds the
statuses of dispatched runs."""

DEVELOP_OPEN = ("auto-release-pr.yaml", "create-release-pr")
DEVELOP_OPEN_STEP = "Show the light checks of this head of develop as open"
DEVELOP_OPEN_PERMISSIONS = {"actions": "write", "contents": "read", "pull-requests": "write", "statuses": "write"}
"""The job that posts it `pending`, its last step (tests/platform/test_auto_release_pr.py runs its script) and the job's
permissions."""

DEVELOP_RESULT = ("platform-pr-check.yml", "check")
DEVELOP_RESULT_STEP = "Report the light result of this head of develop"
DEVELOP_START = ("platform-pr-check.yml", "platform")
DEVELOP_START_STEP = "Open the light result of this head of develop"
DEVELOP_STEPS = frozenset({DEVELOP_OPEN_STEP, DEVELOP_START_STEP, DEVELOP_RESULT_STEP})
"""The three steps, none of `STEPS`: they report a push as well."""
DEVELOP_RUN = "github.ref == 'refs/heads/develop' && (github.event_name == 'push' || inputs.head == github.sha)"
"""The runs whose result is one of a head of develop: a push, and a start by hand for exactly the head it checks."""


def develop_start() -> dict[str, Any]:
    """The step of the part `platform` that opens the result again when a run starts, before the checkout; without a
    status function in its condition it runs only after the fail-closed head check."""
    step = status_step("start", DEVELOP_CONTEXT)
    step["name"] = DEVELOP_START_STEP
    step["if"] = DEVELOP_RUN
    return step


def develop_result() -> dict[str, Any]:
    """The step of the job `check` that posts the result of a head of develop, also after a failed or cancelled part. A
    dispatch by hand counts only for the head it checked: one whose head moved fails before any check and says nothing
    about the tip."""
    step = status_step("final", DEVELOP_CONTEXT)
    step["name"] = DEVELOP_RESULT_STEP
    step["if"] = f"always() && {DEVELOP_RUN}"
    step["env"]["RESULT"] = PARTS_RESULT
    return step


def release_source_final() -> dict[str, Any]:
    """The last step of the release source check: the result of a dispatched run as the status of the required check. A
    run for a replaced head has no result (`release_source_outdated`)."""
    return status_step("final", RELEASE_SOURCE_CONTEXT) | {"if": RELEASE_SOURCE_FINAL}


def release_source_outdated() -> dict[str, Any]:
    """The second step of the release source check (ADR-943, addendum of 2026-12-29): a run for a head a newer one
    replaced shows that head as `pending` under the required name, on either event, and fails when it cannot, so its
    green end never stands alone."""
    lines = [
        'url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"',
        "for try in 1 2 3; do",
        '  if gh api -X POST "repos/$GITHUB_REPOSITORY/statuses/$COMMIT" -f state=pending -f context="$CONTEXT" \\',
        '    -f description="outdated: a newer head replaced this one" -f target_url="$url" > /dev/null; then',
        "    exit 0",
        "  fi",
        '  if [ "$try" -lt 3 ]; then sleep 2; fi',
        "done",
        'echo "::error::the commit status ${CONTEXT} (pending) was not posted"',
        "exit 1",
        "",
    ]
    return {
        "name": RELEASE_SOURCE_OUTDATED_STEP,
        "if": "steps.source.outputs.outdated == 'yes'",
        "env": {
            "GH_TOKEN": "${{ github.token }}",
            "CONTEXT": RELEASE_SOURCE_CONTEXT,
            "COMMIT": "${{ github.event.pull_request.head.sha || github.sha }}",
        },
        "run": "\n".join(lines),
    }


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


PARTS_RESULT = "${{ contains(needs.*.result, 'cancelled') && 'cancelled' || job.status }}"
"""The `RESULT` of the last step of the job `check` of platform-pr-check: `cancelled` when a part was cancelled (a newer
commit or its time limit), so the description says why, else the job's own result."""


def _light(kind: str, name: str, job_name: str) -> dict[str, Any]:
    step = status_step(kind, LIGHT_CONTEXTS[(name, job_name)], head_input=True)
    step["env"]["BRANCH"] = "${{ github.ref_name }}"
    step["env"]["OWN_JOB"] = "${{ job.check_run_id }}"
    step["run"] = LIGHT_RUN
    return step


def light_final(name: str, job_name: str) -> dict[str, Any]:
    """The last step of a light job: its result as the commit status of a dispatched run; in the job `check` of
    platform-pr-check `cancelled` when a part was cancelled (`PARTS_RESULT`), in its part `platform` the result of the
    static checks (`STATIC_RESULT`)."""
    step = _light("final", name, job_name)
    if (name, job_name) == ("platform-pr-check.yml", "platform"):
        step["env"]["RESULT"] = STATIC_RESULT
    elif name == "platform-pr-check.yml":
        step["env"]["RESULT"] = PARTS_RESULT
    return step


def light_start(name: str, job_name: str) -> dict[str, Any]:
    """The second step of a light workflow's first job, right after the fail-closed head check: `pending` for a
    dispatched run (`job_name` is the job of `LIGHT_CONTEXTS`; the step is in the job `LIGHT_START_JOBS` names)."""
    return _light("start", name, job_name)


def all_contexts() -> frozenset[str]:
    """Every context a status step or the gate posts."""
    heavy = {context for jobs in HEAVY_STEPS.values() for context, _kinds in jobs.values()}
    return frozenset(LIGHT_CONTEXTS.values()) | frozenset(heavy)
