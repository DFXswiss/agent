"""The light-check rule of every merge for auto-merge (ADR-1316 P5, ADR-1153 decision 10): a copy of the device's
former `agent_runner.github.checks_rule` without its reads (`PREFIX`, `CODES`, `Light`, `light_of`, `judge`, `code_of`,
`refusal_text` and the form of a workflow run of `workflow_runs` as `workflow_run_of`), the device's words kept,
compared by `tests/platform/hub/automerge/rules/test_light_parity.py` with its frozen copy `checks_rule_original`
(the module left the runner with #2106).

The light checks of a pull request are those its repository's trusted `.github/pr-guard.json` names (`light_of`): the
workflows and checks the `lifecycle` requires, which need a run on the head (in DFXswiss/agent `platform-pr-check` and
`platform-static`, ADR-1921), and the other light workflows of `workflow_approval.workflows`, judged when they ran.
`refusal` answers the refusal text `github.merge` names, None when every light check passed on the head.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_hub.automerge.rules.checks import check_matches, github_id, required_lifecycle, time_of, workflows_state
from agent_hub.automerge.rules.gate import Status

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
    """The light checks of one pull request: `required` workflow paths and check names need a run that passed; `ran`
    workflow paths are judged when they ran."""

    required: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    ran: tuple[str, ...] = ()

    def known(self) -> bool:
        return bool(self.required or self.checks or self.ran)


def light_of(config: Mapping[str, Any], base_ref: str, labels: frozenset[str]) -> Light:
    """The light checks the trusted file names for a pull request into `base_ref` with `labels`."""
    required, checks = required_lifecycle(config, base_ref, labels)
    approval = config.get("workflow_approval")
    listed = approval.get("workflows") if isinstance(approval, Mapping) else None
    ran = tuple(sorted({str(path) for path in listed or ()} - set(required)))
    return Light(required, checks, ran)


def _state(found: str) -> str:
    return {"success": "success", "pending": "pending"}.get(found, "failure")


def judge(light: Light, workflows: list[dict[str, Any]], runs: Iterable[Status]) -> dict[str, list[str]]:
    """The light checks that did not pass, by state (`failure`, `pending`, `missing`): `workflows` as
    `checks.workflows_state` reads them, `runs` the head's check runs newest first (`gate.app_runs_of`)."""
    bad: dict[str, list[str]] = {"failure": [], "pending": [], "missing": []}
    for path in (*light.required, *light.ran):
        if not any(run["path"] == path for run in workflows):
            if path in light.required:
                bad["missing"].append(path)
            continue
        found = _state(workflows_state((path,), workflows))
        if found != "success":
            bad[found].append(path)
    newest: dict[str, str] = {}
    for run in runs:  # newest first: the first run of a name is its newest
        newest.setdefault(run.context, run.state)
    for name in light.checks:
        states = [state for context, state in newest.items() if check_matches(context, name)]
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


def workflow_run_of(item: Mapping[str, Any]) -> dict[str, Any]:
    """One workflow run of `GET /actions/runs?head_sha=` in the form `checks.workflows_state` reads. Its `id` is the
    hub's own, no copy: None where GitHub names none in form (`checks.github_id`), so no newer run hides this one and
    it hides none (`checks.latest`)."""
    known = github_id(item.get("id"))
    return {
        "path": item.get("path"),
        "status": item.get("status"),
        "conclusion": item.get("conclusion"),
        "order": (time_of(item.get("created_at")), known or 0),
        "id": known,
    }


def refusal(light: Light | None, workflows: list[dict[str, Any]], runs: Iterable[Status]) -> str | None:
    """The light-check rule of a merge (`checks_rule.refusal` without its reads): `light_unreadable` for a trusted file
    out of form (None), nothing for a repository without light checks, else the first code that holds."""
    if light is None:
        return refusal_text("light_unreadable")
    if not light.known():
        return None
    found = code_of(judge(light, workflows, runs))
    return None if found is None else refusal_text(*found)
