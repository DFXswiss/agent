"""The commit statuses of dispatched runs (ADR-2111), shared by tests/platform/test_dispatch_status.py and
tests/platform/test_ci_start_rule.py.

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so every job of a light
workflow reports the end of a dispatched run as a commit status: the step `final` posts the job's result. No heavy suite
posts one, since none runs in the CI (ADR-4554). No step posts `pending` on a commit without a result, since GitHub
draws it as waiting: that a run goes shows the check run the hub makes for it (ADR-3794). Only where an earlier result
stands the step `REPLACE_STEP` replaces it by `pending`, so a run that goes is never red by the run before it. Each step
is pinned whole here; only its context, its `RESULT` and the input `head` of a light workflow differ. The status steps
of the light jobs run `LIGHT_RUN` instead of `STATUS_RUN`, so their description says what happened (#2526); the release
source check keeps `STATUS_RUN`.
"""

from __future__ import annotations

from typing import Any

STATUS_RUN = "\n".join(
    [
        "# ADR-2111: every value reaches this script through env; the description is fixed words only",
        'case "$RESULT" in',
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
        'echo "::error::the commit status ${CONTEXT} (${state}) was not posted; the head shows no result of this run"',
        "exit 1",
        "",
    ]
)
"""The one script of every status step, the same text in every file: the state and description from the job's result
(fixed words), the head input of a light workflow when it is a full lower-case SHA (else the run's commit), the run's
link, three tries two seconds apart; a result that is not posted fails the step."""

REPLACE_RUN = r"""# ADR-3794 point 6: GitHub deletes no status, so only `pending` takes an earlier result off
# the commit while this run goes; where none stands nothing is posted, and a read or a post that
# fails never stops the run
sha="$COMMIT"
if [[ "$HEAD_INPUT" =~ ^[0-9a-f]{40}$ ]]; then sha="$HEAD_INPUT"; fi
url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
api="repos/$GITHUB_REPOSITORY"
standing=""
for try in 1 2 3; do
  if standing=$(gh api --paginate "$api/commits/$sha/status?per_page=100" \
    --jq '.statuses[] | select(.state != "pending") | .context'); then break; fi
  standing=""
  if [ "$try" = 3 ]; then echo "::warning::the statuses of ${sha} were not read; an earlier result may stand"; fi
  if [ "$try" -lt 3 ]; then sleep 2; fi
done
while IFS= read -r context; do
  if [ -z "$context" ] || ! grep -qxF -- "$context" <<< "$standing"; then continue; fi
  for try in 1 2 3; do
    if gh api -X POST "$api/statuses/$sha" -f state=pending -f context="$context" \
      -f description="running again; the earlier result no longer counts" -f target_url="$url" > /dev/null; then
      echo "the earlier result of ${context} no longer counts"
      break
    fi
    if [ "$try" = 3 ]; then echo "::warning::the earlier result of ${context} still stands"; fi
    if [ "$try" -lt 3 ]; then sleep 2; fi
  done
done <<< "$CONTEXTS"
"""
"""The one script of the step that takes an earlier result off the commit while a run repeats it (ADR-3794 point 6):
for each line of `CONTEXTS` whose newest status is no `pending` it posts `pending`, and nothing for any other."""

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
echo "::error::the commit status ${CONTEXT} (${state}) was not posted; the head shows no result of this run"
exit 1
"""
"""The script of the status steps of the light jobs (#2526): the description says what happened. The time starts at the
earliest start of the attempt's jobs that ran, since the result of platform-pr-check is posted by its last job `check`,
which starts after the parts (ADR-1998, amendment on runners of their own). `success` reads `passed in M:SS`; without a
read start it says only `passed`, never a time it could not read. `failure` names the part `FAILED_PART` the job `check`
wrote, fixed words (`failed: <part>`), else the first failed step of this job (`failed: <step>`, the attempt's job whose
ID is `OWN_JOB`, GitHub's `job.check_run_id` of this job, not a match by runner or name), never a step of another job;
`cancelled` reads `cancelled by a newer commit` when the tip of the branch (`BRANCH`, the run's `github.ref_name`) is no
longer the head, `cancelled by the time limit` when GitHub's annotation of any job of the attempt says it exceeded its
maximum execution time, else `cancelled`; it reads no limit of its own, so a change of `timeout-minutes` needs no change
here. Every read is `|| true`: a read that fails leaves the shorter text, never a failed step. The description is cut to
the 140 characters GitHub keeps; the post, its three tries and the end are those of `STATUS_RUN`. The context names
stay."""

LIGHT_PERMISSIONS = {"actions": "read", "checks": "read", "contents": "read", "statuses": "write"}
"""The job permissions of the job `check` of platform-pr-check, which posts every result: `actions: read` for the reads
of its own run's jobs, `checks: read` for the annotations of the run's jobs, which `LIGHT_RUN` makes."""

PART_PERMISSIONS = {"contents": "read"}
"""The job permissions of the job `static` of platform-static and of the parts of platform-pr-check: they post nothing.
The parts run code of the branch, which could take a token of a later step of the same job
(tests/platform/test_ci_token_apart.py)."""

BEGIN = "begin"
BEGIN_PERMISSIONS = {"contents": "read", "statuses": "write"}
"""The first job of platform-pr-check and its permissions: it posts no result and only takes earlier ones off the commit
(`light_replace`)."""

PLATFORM_OUTPUTS = {
    "static": "${{ steps.static.outcome }}",
    "judged": "${{ steps.lists.outputs.judged }}",
    "job": "${{ job.check_run_id }}",
    "attempt": "${{ github.run_attempt }}",
}
"""What the part `platform` hands to the job `check`, which posts it."""

QUIET_LIGHT = ("platform-static.yml", "static")
"""The light workflow that posts no status (ADR-2775): its checks run in the part `platform` of platform-pr-check, whose
job `check` posts their context; its one job keeps its triggers and name for the readers of its run and ends
within seconds."""

DISPATCH = "github.event_name == 'workflow_dispatch'"
STEPS = {
    "final": (
        "Report the result of the dispatched run as a commit status",
        f"always() && {DISPATCH}",
        "${{ job.status }}",
    ),
}
"""The status step by its kind: name, condition and `RESULT`. It holds `github.event_name == 'workflow_dispatch'`, so a
push or merge queue run posts nothing."""

STATIC_CONTEXT = "platform-static / static (workflow_dispatch)"

LIGHT_CONTEXTS = {
    ("platform-pr-check.yml", "check"): "platform-pr-check / check (workflow_dispatch)",
}
"""The context of the light job that posts a result last: the job `check` the run's. It also posts the one of the static
checks of the part `platform` (`static_result`), which platform-static posted before ADR-2775 and keeps its name."""

GATE_CONTEXTS = {
    "platform-pr-check.yml": LIGHT_CONTEXTS[("platform-pr-check.yml", "check")],
    "platform-static.yml": STATIC_CONTEXT,
}
"""The context the gate names per light workflow file it dispatches. It posts one only when the workflow file at the
head names it in a line `CONTEXT: <context>` (its `reports`): platform-pr-check does; platform-static does not since
ADR-2775, so the gate posts nothing for it, and the job `check` of platform-pr-check posts that context."""

STATIC_STEP = "Report the result of the static checks as a commit status"
STATIC_RESULT = (
    "${{ needs.platform.outputs.static == 'success' && 'success' || needs.platform.result == 'cancelled' && "
    "'cancelled' || 'failure' }}"
)
"""The `RESULT` of the step `STATIC_STEP` of the job `check`: the result of the step `static` of the part `platform`,
also when a later step of it fails or it is cancelled after that; `cancelled` when it was cancelled before; else
`failure`."""

REPLACE_STEP = "An earlier result counts no longer while this run goes"
AGAIN = "github.run_attempt > 1"
"""What the step asks besides in a job that other jobs of its run precede: they took the earlier result off, unless a
person repeats the failed jobs alone."""


def replace_step(contexts: str, condition: str) -> dict[str, Any]:
    """The exact step that replaces an earlier result of `contexts`, one a line, by `pending`, as the YAML loads it."""
    env = {
        "GH_TOKEN": "${{ github.token }}",
        "CONTEXTS": contexts,
        "HEAD_INPUT": "${{ inputs.head }}",
        "COMMIT": "${{ github.sha }}",
    }
    return {"name": REPLACE_STEP, "if": condition, "env": env, "run": REPLACE_RUN}


RELEASE_SOURCE = ("platform-release-source.yml", "source")
"""The release source check, dispatched by the release automation on the head branch of the release pull request it
opened (ADR-943, addendum): its last step posts the result of a dispatched run as a status."""

RELEASE_SOURCE_CONTEXT = "release source branch"
"""Its context is, on purpose, the required check `release source branch` itself: GitHub does not evaluate the check run
of a dispatched run for a required check, but it does evaluate this status. It is no context of `all_contexts`, which
must stay apart from every required check."""

RELEASE_SOURCE_PERMISSIONS = {"contents": "read", "pull-requests": "read", "statuses": "write"}
"""The job permissions of the release source check: it reads the pull request's facts and posts its status."""

RELEASE_SOURCE_JUDGED = "steps.source.outputs.outdated != 'yes' && steps.source.outputs.merged != 'yes'"
"""The condition of its steps after the first two: the head it checks was neither replaced by a newer one nor merged."""

RELEASE_SOURCE_FINAL = f"always() && {RELEASE_SOURCE_JUDGED} && {DISPATCH}"
"""The condition of its last step."""

RELEASE_SOURCE_NOT_JUDGED_STEP = "Show the replaced or merged head as not judged"
"""The name of its step for a head it does not judge, none of `STEPS`: it posts no result
(`release_source_not_judged`)."""


LISTS_STEP = "The two lists of the release gate"
"""The step of the part `platform` that judges the two lists (ADR-2559, amendment of 2026-12-27). It runs a script of
the branch, so its job has no token that writes; tests/platform/test_list_checks.py runs its script and the one of
`LISTS_POST_STEP`."""

LISTS_POST_STEP = "Post the verdicts on the two lists of the release gate"
"""The step of the job `check`, which holds the token and no file of the branch, that posts the verdicts as commit
statuses of their own, on a push to develop as well. A verdict is not the result of a run, so it is none of `STEPS`."""

LISTS_CONDITION = "${{ !cancelled() && steps.static.outcome == 'success' }}"
"""The condition of the first one: also after a failed consistency test, and never unless the static checks passed,
which run only after the fail-closed head check (ADR-902)."""

LISTS_POST_CONDITION = (
    "${{ !cancelled() && needs.platform.result != 'cancelled' && needs.platform.outputs.static == 'success' }}"
)
"""The condition of the second one: the same, asked from the job `check`."""

LISTS_CONTEXTS = ("heavy results check", "response times check")
"""The contexts the second one posts (`HEAVY` and `TIMES` of scripts/list_checks.py)."""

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
automation posts it `pending` on every pushed head and on the tip, "no finished run yet", and the job `check` of
platform-pr-check its result. No ruleset requires it, and it is no context of `all_contexts`, which holds the
statuses of dispatched runs."""

DEVELOP_OPEN = ("auto-release-pr.yaml", "create-release-pr")
DEVELOP_OPEN_STEP = "Show the light checks of this head of develop as open"
DEVELOP_OPEN_PERMISSIONS = {"actions": "write", "contents": "read", "pull-requests": "write", "statuses": "write"}
"""The job that posts it `pending`, its last step (tests/platform/test_auto_release_pr.py runs its script) and the job's
permissions."""

DEVELOP_RESULT = ("platform-pr-check.yml", "check")
DEVELOP_RESULT_STEP = "Report the light result of this head of develop"
DEVELOP_REPLACE_STEP = "An earlier light result of this head of develop counts no longer while this run goes"
DEVELOP_STEPS = frozenset({DEVELOP_OPEN_STEP, DEVELOP_REPLACE_STEP, DEVELOP_RESULT_STEP})
"""The steps, none of `STEPS`: they report a push as well."""
DEVELOP_RUN = "github.ref == 'refs/heads/develop' && (github.event_name == 'push' || inputs.head == github.sha)"
"""The runs whose result is one of a head of develop: a push, and a start by hand for exactly the head it checks."""


def light_replace(job_name: str) -> list[dict[str, Any]]:
    """The two steps of a job of platform-pr-check: the contexts of a dispatched run and the one of a head of develop.
    The job `BEGIN` starts with every run and has them right after its head check, and so has the job `check`, for a
    repeat that leaves the job `BEGIN` out. The parts have none: they run code of the branch, so they hold no token."""
    if job_name not in (BEGIN, "check"):
        return []
    again = "" if job_name == BEGIN else f"{AGAIN} && "
    check = LIGHT_CONTEXTS[("platform-pr-check.yml", "check")]
    dispatched = f"{check}\n{STATIC_CONTEXT}\n" if job_name == BEGIN else check
    develop = replace_step(DEVELOP_CONTEXT, f"{again}{DEVELOP_RUN}")
    return [
        replace_step(dispatched, again + DISPATCH),
        {**develop, "name": DEVELOP_REPLACE_STEP},
    ]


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
    run for a replaced or merged head has no result (`release_source_not_judged`)."""
    return status_step("final", RELEASE_SOURCE_CONTEXT) | {"if": RELEASE_SOURCE_FINAL}


def release_source_not_judged() -> dict[str, Any]:
    """The second step of the release source check (ADR-943, addenda of 2026-12-29 and 2026-12-30): a run for a head a
    newer one replaced, or whose pull request is merged at it, shows that head as `pending` under the required name, on
    either event, and fails when it cannot, so its green end never stands alone."""
    lines = [
        'description="outdated: a newer head replaced this one"',
        'if [ "$MERGED" = yes ]; then description="not judged: the pull request was merged already"; fi',
        'url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"',
        "for try in 1 2 3; do",
        '  if gh api -X POST "repos/$GITHUB_REPOSITORY/statuses/$COMMIT" -f state=pending -f context="$CONTEXT" \\',
        '    -f description="$description" -f target_url="$url" > /dev/null; then',
        "    exit 0",
        "  fi",
        '  if [ "$try" -lt 3 ]; then sleep 2; fi',
        "done",
        'echo "::error::the commit status ${CONTEXT} (pending) was not posted"',
        "exit 1",
        "",
    ]
    return {
        "name": RELEASE_SOURCE_NOT_JUDGED_STEP,
        "if": "steps.source.outputs.outdated == 'yes' || steps.source.outputs.merged == 'yes'",
        "env": {
            "GH_TOKEN": "${{ github.token }}",
            "CONTEXT": RELEASE_SOURCE_CONTEXT,
            "COMMIT": "${{ github.event.pull_request.head.sha || github.sha }}",
            "MERGED": "${{ steps.source.outputs.merged }}",
        },
        "run": "\n".join(lines),
    }


def status_step(kind: str, context: str, *, head_input: bool = False) -> dict[str, Any]:
    """The exact status step of `kind` for `context`, as the YAML loads it; it posts on the run's own commit."""
    name, condition, result = STEPS[kind]
    step: dict[str, Any] = {"name": name, "if": condition}
    env = {"GH_TOKEN": "${{ github.token }}", "CONTEXT": context, "RESULT": result}
    if head_input:
        env["HEAD_INPUT"] = "${{ inputs.head }}"
    step["env"] = env | {"COMMIT": "${{ github.sha }}"}
    step["run"] = STATUS_RUN
    return step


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
    """The last step of the job `check` of platform-pr-check: its result as the commit status of a dispatched run,
    `cancelled` when a part was cancelled (`PARTS_RESULT`)."""
    step = _light("final", name, job_name)
    step["env"]["RESULT"] = PARTS_RESULT
    return step


def static_result() -> dict[str, Any]:
    """The step of the job `check` that posts the result of the static checks of a dispatched run, also after a failed
    or cancelled part. `OWN_JOB` is the check run of the part, whose failed step the description names."""
    step = _light("final", *DEVELOP_RESULT)
    step["name"] = STATIC_STEP
    step["env"] |= {"CONTEXT": STATIC_CONTEXT, "RESULT": STATIC_RESULT, "FAILED_PART": ""}
    step["env"]["OWN_JOB"] = "${{ needs.platform.outputs.job }}"
    return step


def all_contexts() -> frozenset[str]:
    """Every context a status step or the gate posts."""
    return frozenset(LIGHT_CONTEXTS.values()) | {STATIC_CONTEXT}
