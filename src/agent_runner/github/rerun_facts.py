"""The facts of a `github.rerun` the runner reads for the hub, and the sentence of the hub's refusal (ADR-3800; rule
E-76, ADR-820).

Which run a session may re-run beside the runs of its own task's pull requests is the **hub's** decision
(`agent_hub.operations.rerun`, check H4d of the registration). The hub never sees the parameters and does not read
GitHub, so the pre-check (`actions.rerun_check`) reads the run and names its facts in the registration
(`rerun_target`): the repository, `own`, `fork`, `event`, `branch`, `tag` and `workflow`. The runner refuses nothing by
them.

- `facts(repo, run, own=, tag=)`: the facts of GitHub's answer `run`; a value that does not have the form of the
  contract is null, which the hub refuses as `unknown`.
- `reads_tag(found)`: whether the hub needs to know if the run's branch name is also a tag's: not for the task's own
  run, a fork's run, a release event, a run without a branch and a pull request's event, whose branch is never a tag.
- `field(op_type, noted, enabled=)`: `rerun_target` of the registration, only towards a hub that takes it
  (`hub_takes`, `limits.api` `HUB_API` or more).
- `older_hub(op_type, noted, desired)`: towards an older hub, which decides nothing here, a run that is not the task's
  own is refused on the device as before (`NOT_OWN`).
- `parse_refused(value)`: the reason of a rejected answer (`ValueError` for any other form); `sentence(reason)`: what
  the session reads, the reason and the way that works.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.operations.extensions import CheckFailed

TYPE = "github.rerun"
DATA = "rerun_target"
"""The key of the facts in the pre-check data, in the registration and in the answer of a refusal."""
HUB_API = 20
"""`limits.api` of a hub that takes `rerun_target` in a registration."""
EVENT_RE = re.compile(r"[a-z_]{1,64}")
WORKFLOWS = ".github/workflows/"
RELEASE_EVENTS = frozenset({"release", "deployment", "deployment_status"})
"""The events the hub refuses whatever the refs say: no ref is read for them."""
NOT_OWN = (
    "The run does not belong to a pull request of this task: github.rerun re-runs only a run of the head repository"
    " and head branch (or head commit) of a pull request this task opened or found with github.create_pull_request."
)
WAY = " An admin of the organization re-runs it with `agent-platform workflow-run rerun`, or on GitHub."
SENTENCES = {
    "fork": "The run belongs to a fork, and a session re-runs only runs of the repository itself." + WAY,
    "release_event": "The run was started by a release or a deployment, which the platform leaves to a person." + WAY,
    "tag": "The run belongs to a tag, and the platform leaves a release to a person." + WAY,
    "release_branch": (
        "The run is on main, master, staging or a branch whose name holds deploy, release, prd, prod or publish, and"
        " the platform leaves a release to a person." + WAY
    ),
    "release_workflow": (
        "The name of the run's workflow file holds deploy, release, prd, prod or publish, and the platform leaves a"
        " release to a person." + WAY
    ),
    "coordinated": (
        "The run does not belong to a pull request of this task, and in this repository the hub gives the one heavy"
        " slot of each branch and the order of the runs." + WAY
    ),
    "unknown": (
        "GitHub's answers do not tell whether the run is a release (its event, its branch, its workflow file, or"
        " whether the branch name is a tag's), so the hub refuses it." + WAY
    ),
}
"""The hub's reasons of a refusal of H4d (`rerun_target: {refused}` of a rejected answer) and their sentences."""
GENERAL = "The hub refused the re-run of a run that does not belong to a pull request of this task." + WAY


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `rerun_target` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 255 else None


def facts(repo: str, run: Mapping[str, Any], *, own: bool, tag: bool | None = None) -> dict[str, Any]:
    """`rerun_target` of the run GitHub answered (module docstring); a missing head repository (a deleted fork's is
    `null`) counts as a fork. The path of a run may name the ref it was read at (`...yml@refs/heads/x`)."""
    head = run.get("head_repository")
    name = head.get("full_name") if isinstance(head, Mapping) else None
    event = run.get("event")
    path = run.get("path")
    file = path.split("@", 1)[0] if isinstance(path, str) else ""
    return {
        "repo": repo,
        "own": own,
        "fork": not isinstance(name, str) or name.lower() != repo.lower(),
        "event": event if isinstance(event, str) and EVENT_RE.fullmatch(event) else None,
        "branch": _text(run.get("head_branch")),
        "tag": tag,
        "workflow": _text(file.removeprefix(WORKFLOWS)) if file.startswith(WORKFLOWS) else None,
    }


def of_pull(event: object) -> bool:
    """The event is one of a pull request (`pull_request`, `pull_request_target`, `pull_request_review`, ...)."""
    return isinstance(event, str) and event.startswith("pull_request")


def reads_tag(found: Mapping[str, Any]) -> bool:
    """Whether the pre-check reads if the branch name of the facts `found` is a tag's (module docstring)."""
    if found["own"] or found["fork"] or found["branch"] is None:
        return False
    return found["event"] not in RELEASE_EVENTS and not of_pull(found["event"])


def field(op_type: str, noted: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """The registration's `rerun_target` from the pre-check data `noted`, empty for every other registration."""
    found = noted.get(DATA)
    return {DATA: dict(found)} if enabled and op_type == TYPE and isinstance(found, Mapping) else {}


def older_hub(op_type: str, noted: Mapping[str, Any], desired: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The error of a run that is not the task's own towards a hub that does not decide it, None otherwise."""
    found = noted.get(DATA)
    if op_type != TYPE or not isinstance(found, Mapping) or found.get("own") is True or hub_takes(desired):
        return None
    return CheckFailed("rights_denied", message=NOT_OWN).error()


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `rerun_target` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if not isinstance(reason, str) or reason not in SENTENCES:
        raise ValueError("decision")
    return reason


def sentence(reason: str | None) -> str:
    """The sentence of the hub's refusal of H4d by its reason; `GENERAL` for an answer that names none."""
    return GENERAL if reason is None else SENTENCES[reason]
