"""The commit statuses of dispatched runs (ADR-2111), shared by tests/platform/test_dispatch_status.py and
tests/platform/test_ci_start_rule.py.

GitHub lists no check run of a `workflow_dispatch` run in a pull request's checks section, so every job of a light
workflow and every heavy suite reports a dispatched run as a commit status: the step `start` posts `pending`, the step
`final` the job's result, and the step `cancel` of a job before a suite's aggregator posts `error` when the run is
cancelled. Each step is pinned whole here; only its context, its `RESULT`, the input `head` of a light workflow and a
`working-directory` (in a job whose default directory does not exist before the checkout) differ.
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
so a push or merge queue run posts nothing (in a called run the event is the caller's, the release suites' dispatch)."""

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
    },
    "platform-runner.yml": {
        "plan": ("platform-runner (workflow_dispatch)", ("start", "cancel")),
        "runner": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "realhub": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "timing": ("platform-runner (workflow_dispatch)", ("cancel",)),
        "combine": ("platform-runner (workflow_dispatch)", ("final",)),
    },
    "platform-guest-linux.yml": {
        "guest-linux": ("platform-guest-linux / guest-linux (workflow_dispatch)", ("start", "final")),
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
    },
}
"""Each heavy suite's jobs with their context and status steps: a suite with an aggregator (`pytest`, `combine`,
`merge`, which runs unless the run was cancelled and fails when a job before it did not pass) has one context, posted
`pending` by its first jobs and set by the aggregator; each job before the aggregator posts `error` when the run is
cancelled. `platform-web` has no aggregator, so each of its jobs has a context of its own. A `start` step is a job's
first step and a `cancel` or `final` step its last."""

CALLERS = {
    ("platform-runner.yml", "guest-linux"): "./.github/workflows/platform-guest-linux.yml",
}
"""Jobs of a heavy suite that call a suite: they grant `PERMISSIONS`, since a called workflow gets no more."""


CLEANUP_RUN = "\n".join(
    [
        "# ADR-2111, amendment of 2026-12-23: a suite that ended without passing leaves no pending status of this run",
        'url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"',
        'case "$RESULT" in',
        "  cancelled) description=cancelled ;;",
        '  *) description="ended without a result" ;;',
        "esac",
        'found=""',
        "for try in 1 2 3; do",
        '  if found="$(gh api "repos/$GITHUB_REPOSITORY/commits/$COMMIT/status?per_page=100" \\',
        "    --jq '.statuses[] | [.context, .state, .target_url] | @tsv')\"; then",
        "    break",
        "  fi",
        '  if [ "$try" -eq 3 ]; then',
        '    echo "::error::the commit statuses of the head were not read; a pending status of this run may stay"',
        "    exit 1",
        "  fi",
        "  sleep 2",
        "done",
        "failed=0",
        "while IFS= read -r context; do",
        '  if [ -z "$context" ]; then continue; fi',
        '  line="$(printf \'%s\\tpending\\t%s\' "$context" "$url")"',
        '  if ! printf \'%s\\n\' "$found" | grep -Fxq -- "$line"; then continue; fi',
        "  posted=no",
        "  for try in 1 2 3; do",
        '    if gh api -X POST "repos/$GITHUB_REPOSITORY/statuses/$COMMIT" -f state=error -f context="$context" \\',
        '      -f description="$description" -f target_url="$url" > /dev/null < /dev/null; then',
        "      posted=yes",
        "      break",
        "    fi",
        '    if [ "$try" -lt 3 ]; then sleep 2; fi',
        "  done",
        '  if [ "$posted" = no ]; then',
        '    echo "::error::the commit status ${context} (error) was not posted; the head keeps a pending status"',
        "    failed=1",
        "  fi",
        'done <<< "$CONTEXTS"',
        'exit "$failed"',
        "",
    ]
)
"""The script of the second step of each `report <suite>` job of the release suites (ADR-2111, amendment of
2026-12-23). A run cancelled after every job before a suite's aggregator ended but before the aggregator started skips
the aggregator (`if: !cancelled()`), and no job of the suite runs any more to post its `cancel` step: the `pending`
its first jobs posted would stay on the head until a new run. The report job runs after the suite ended, also in a
cancelled run (`always()`), and turns every status of the suite that still stands `pending` with this run's link into
`error` (`cancelled`, or `ended without a result`), a final state that never counts as passed. A status of another run
or a final one stays as it is. Every value comes through env; a failed read or post fails the step."""

REPORT_PERMISSIONS = {"actions": "write", "contents": "read", "statuses": "write"}
"""The permissions of a `report <suite>` job: `actions: write` for its dispatch of the release gate on main,
`statuses: write` for its second step. It checks out nothing and runs no code of the commit."""

CLEANUP_NAME = "Turn a pending status of the suite into its final state"


def suite_contexts(name: str) -> list[str]:
    """Every context a run of the heavy suite `name` posts, in file order, the suites it calls included."""
    contexts: list[str] = []
    for context, _kinds in HEAVY_STEPS[name].values():
        if context not in contexts:
            contexts.append(context)
    for (caller, _job), target in CALLERS.items():
        if caller == name:
            contexts += [c for c in suite_contexts(target.rsplit("/", 1)[-1]) if c not in contexts]
    return contexts


def cleanup_step(name: str) -> dict[str, Any]:
    """The second step of the job `report <suite>` of the release suites for the heavy suite file `name`."""
    suite = name.removesuffix(".yml")
    return {
        "name": CLEANUP_NAME,
        "if": f"needs.{suite}.result != 'success'",
        "env": {
            "GH_TOKEN": "${{ github.token }}",
            "CONTEXTS": "".join(f"{context}\n" for context in suite_contexts(name)),
            "RESULT": f"${{{{ needs.{suite}.result }}}}",
            "COMMIT": "${{ github.sha }}",
        },
        "run": CLEANUP_RUN,
    }


def status_step(kind: str, context: str, *, head_input: bool = False, workdir: bool = False) -> dict[str, Any]:
    """The exact status step of `kind` for `context`, as the YAML loads it."""
    name, condition, result = STEPS[kind]
    step: dict[str, Any] = {"name": name, "if": condition}
    if workdir:
        step["working-directory"] = "."
    env = {"GH_TOKEN": "${{ github.token }}", "CONTEXT": context, "RESULT": result}
    if head_input:
        env["HEAD_INPUT"] = "${{ inputs.head }}"
    step["env"] = env | {"COMMIT": "${{ github.sha }}"}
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
