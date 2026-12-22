"""The device's light-check rule of every merge as it was before WP-29a (#1938) removed its last caller (a frozen copy
of `agent_runner.github.checks_rule` at develop 8eceb83, test code only): the reference the hub's copy of the rule
(`agent_hub.automerge.rules.light`) proves its parity against, and the light-check rule of the reader
`device_original`. No device runs it.

The original module docstring follows.

The light-check rule of every merge (ADR-1153 decision 10: a merge never takes a head whose light checks failed or
never ran).

`github.merge` read the checks of the head only when the workgroup's criterion `checks_green` was on or agent CI's gate
named the repository, so #1203 merged at a head whose light check had failed. This module reads the light checks of
exactly the head for every merge and names what is missing; no switch turns it off.

**Which checks are light** (`light_of`): the repository's own trusted `.github/pr-guard.json` on the default branch's
tip (`automerge.trusted_config`, the file auto-merge reads; no list of the device's own). Required are the workflows and
checks its `lifecycle` requires of the pull request (`automerge.required_lifecycle`: `required_workflows`, the
`conditional_workflows` the base or a label selects, and their `required_checks`): each needs a run on the head, and a
missing, skipped, cancelled or running one refuses. In this repository both light workflows, `platform-pr-check` and
`platform-static`, are required (ADR-1921). The other workflows of `workflow_approval.workflows` (ADR-863 point 3) are
judged when they ran on the head: a head without their run is no missing check, but a run that did not pass blocks. A
repository whose file names none of them, or that has no such file, has no light checks here.

**Exactly the head, the newest run** (`judge`): the workflow runs of the head commit (`GET /actions/runs?head_sha=`),
whatever their event - a release pull request's light checks are the push runs of its head commit (ADR-957) - and the
check runs of the head commit with `filter=all` (`merge.app_runs_of`). Per workflow the newest run decides
(`automerge.workflows_state`: by `created_at`, then ID; a skipped run only while no older run did work), per required
check name the newest run of each matching name (by ID). A run that was cancelled because a newer run of the same name
replaced it on the same head is no result; a newest run that is cancelled, neutral or failed is, and so is a newest
check run that is skipped. A skipped workflow run checked nothing: an older run of that workflow on the same commit
that did work decides instead (auto-merge's judgement of its required workflows), and a workflow whose only runs are
skipped did not pass.

**The refusal** (`refusal`): `rights_denied` with `checks_rule=<code>: <sentence>` (the form of `review_rule=` and
`comment_rules=`), the first of `CODES` that holds; a trusted file the guard's schema refuses is `light_unreadable`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.github.client import GitHubClient

PREFIX = "checks_rule="
CODES: Mapping[str, str] = {
    "light_unreadable": (
        "The light checks of this repository could not be read (its trusted .github/pr-guard.json is out of form);"
        " fix that file on the default branch."
    ),
    "light_failed": (
        "The newest run of the light check {names} did not pass on head_sha: fix it, push, and merge the new head once"
        " its light checks are green."
    ),
    "light_pending": "The light check {names} still runs on head_sha: wait until it passed, then merge again.",
    "light_missing": (
        "The light check {names} has no run on head_sha: post the Review 1 comment of exactly this head (it starts"
        " the light checks), wait until they passed, then merge again."
    ),
}
"""The refusal codes in the order they are checked, with their sentence."""
WORKFLOW_PAGES = 10
"""At most this many pages of the head's workflow runs; a longer list does not read."""


@dataclass(frozen=True)
class Light:
    """The light checks of one pull request (module docstring): `required` workflow paths and check names need a run
    that passed; `ran` workflow paths are judged when they ran."""

    required: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    ran: tuple[str, ...] = ()

    def known(self) -> bool:
        return bool(self.required or self.checks or self.ran)


def light_of(config: Mapping[str, Any], base_ref: str, labels: frozenset[str]) -> Light:
    """The light checks the trusted file names for a pull request into `base_ref` with `labels` (module docstring);
    `config` is the file as `automerge.trusted_config` normalised it."""
    from agent_runner.github import automerge  # noqa: PLC0415 - auto-merge imports `merge`, which imports this module

    required, checks = automerge.required_lifecycle(config, base_ref, labels)
    approval = config.get("workflow_approval")
    listed = approval.get("workflows") if isinstance(approval, Mapping) else None
    ran = tuple(sorted({str(path) for path in listed or ()} - set(required)))
    return Light(required, checks, ran)


def _state(found: str) -> str:
    return {"success": "success", "pending": "pending"}.get(found, "failure")


def judge(light: Light, workflows: list[dict[str, Any]], runs: Iterable[Any]) -> dict[str, list[str]]:
    """The light checks that did not pass, by state (`failure`, `pending`, `missing`; module docstring): `workflows`
    as `automerge.workflows_state` reads them, `runs` the head's check runs newest first (`merge.Status`)."""
    from agent_runner.github import automerge  # noqa: PLC0415 - see light_of

    bad: dict[str, list[str]] = {"failure": [], "pending": [], "missing": []}
    for path in (*light.required, *light.ran):
        if not any(run["path"] == path for run in workflows):
            if path in light.required:
                bad["missing"].append(path)
            continue
        found = _state(automerge.workflows_state((path,), workflows))
        if found != "success":
            bad[found].append(path)
    newest: dict[str, str] = {}
    for run in runs:  # newest first: the first run of a name is its newest
        newest.setdefault(run.context, run.state)
    for name in light.checks:
        states = [state for context, state in newest.items() if automerge.check_matches(context, name)]
        if not states:
            bad["missing"].append(name)
        elif any(state != "success" for state in states):
            bad["pending" if all(s in ("success", "pending") for s in states) else "failure"].append(name)
    return bad


def code_of(bad: Mapping[str, list[str]]) -> tuple[str, list[str]] | None:
    """The refusal code and the checks it names, None when every light check passed."""
    for found, word in (("light_failed", "failure"), ("light_pending", "pending"), ("light_missing", "missing")):
        if bad.get(word):
            return found, list(bad[word])
    return None


def refusal_text(found: str, names: Iterable[str] = ()) -> str:
    """`checks_rule=<code>: <sentence>` of a code of `CODES`."""
    return f"{PREFIX}{found}: " + CODES[found].format(names=", ".join(names) or "-")


async def workflow_runs(client: GitHubClient, repo: str, head: str) -> list[dict[str, Any]]:
    """Every workflow run of the head commit, whatever its event or pull request (a run belongs to its commit), in the
    form `automerge.workflows_state` reads; `GitHubError` for a list that does not read."""
    from agent_runner.github import ops  # noqa: PLC0415

    found = await client.items(
        f"/repos/{repo}/actions/runs", key="workflow_runs", max_pages=WORKFLOW_PAGES, query={"head_sha": head}
    )
    runs: list[dict[str, Any]] = []
    for raw in found:
        item = ops.obj(raw)
        ident = item.get("id")
        runs.append(
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "order": (str(item.get("created_at") or ""), ident if type(ident) is int else 0),
            }
        )
    return runs


async def light_for(client: GitHubClient, repo: str, number: int) -> Light | None:
    """The light checks of the pull request (`light_of` of the trusted file on the default branch's tip); None for a
    trusted file the guard's schema refuses."""
    from agent_runner.github import automerge, ops  # noqa: PLC0415 - see light_of

    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    base_ref, default = await automerge._branches(client, repo, pull)
    try:
        config = await automerge.trusted_config(client, repo, default)
    except automerge.Unread:
        return None
    return light_of(config, base_ref, automerge._labels(pull))


async def refusal(
    client: GitHubClient, repo: str, number: int, *, head: str, failure: Callable[..., Exception]
) -> None:
    """The light-check rule of a merge: raises `failure("rights_denied", message=...)` with `refusal_text` unless every
    light check of the pull request passed on exactly `head` (module docstring); nothing for a repository without light
    checks. A list that does not read raises its `GitHubError` (no merge without the check)."""
    from agent_runner.github import merge  # noqa: PLC0415 - `merge` imports this module

    light = await light_for(client, repo, number)
    if light is None:
        raise failure("rights_denied", message=refusal_text("light_unreadable"))
    if not light.known():
        return
    workflows = await workflow_runs(client, repo, head) if light.required or light.ran else []
    runs = await merge.app_runs_of(client, repo, head) if light.checks else ()
    found = code_of(judge(light, workflows, runs))
    if found is not None:
        raise failure("rights_denied", message=refusal_text(*found))
