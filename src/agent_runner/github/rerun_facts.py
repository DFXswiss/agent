"""The facts of a `github.rerun` the runner reads for the hub, and the sentence of the hub's refusal (ADR-3800; rule
E-76, ADR-820).

Which run a session may re-run - beside the runs of its own task's pull requests, and none of a workflow that did heavy
work in the CI, its own task's included - is the **hub's** decision
(`agent_hub.operations.rerun`, check H4d of the registration). The hub never sees the parameters and does not read
GitHub, so the pre-check (`actions.rerun_check`) names the facts of the run it reads anyway in the registration
(`rerun_target`): the repository, `run_id`, `own`, `fork`, `event`, `branch` and `workflow`. Whether the branch is one
or a tag the hub tells by the deliveries it keeps (KONZEPT E-93). The runner refuses nothing by the facts.

- `facts(repo, run_id, run, own=)`: the facts of GitHub's answer `run`; a value that does not have the form of the
  contract is null, which the hub refuses as `unknown`.
- `workflow_file(path)`: the whole file name in a run's path, also one that holds an `@`; None for any other path.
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
PATH_RE = re.compile(r"\.github/workflows/([^/\x00-\x1f]+\.ya?ml)(?:@refs/(?:heads|tags|pull)/[^\x00-\x1f]+)?")
"""The path of a run: a file directly below `.github/workflows/`, and in some answers the ref it was read at. The name
of the file may hold an `@` and holds no slash, so the ref begins at the one `@refs/` behind the file's ending."""
NOT_OWN = (
    "The run does not belong to a pull request of this task: github.rerun re-runs only a run of the head repository"
    " and head branch (or head commit) of a pull request this task opened or found with github.create_pull_request."
)
WAY = " An admin of the organization re-runs it with `agent-platform workflow-run rerun`, or on GitHub."
HEAVY = "heavy_workflow"
"""The hub names this reason only to a runner that announced `rerun.heavy` (`agent_runner.sync.ws.FEATURES`)."""
SENTENCES = {
    "fork": "The run belongs to a fork, and a session re-runs only runs of the repository itself." + WAY,
    "release_event": "The run was started by a release or a deployment, which the platform leaves to a person." + WAY,
    "tag": "The run belongs to a tag, and the platform leaves a release to a person." + WAY,
    "release_branch": (
        "The run is on a release branch, and the platform leaves a release to a person: a branch the setting of the"
        " organization names (`agent-platform repo release-branches show`), every branch while it has no such setting,"
        " or one whose name holds deploy, release, prd, prod or publish." + WAY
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
        "Nothing the hub has proves that the run belongs to a branch and is no release: GitHub names no event, branch"
        " or workflow file of it, or the hub keeps no delivery of the push that started it, or it was started by hand"
        " or by another event a tag can start. Of a run a push started the hub may not know it yet, because it first"
        " compares its deliveries with GitHub's list, or it missed a push around the run, which may have been a tag's."
        " Ask again two minutes after the run was made; after that, asking again usually does not help." + WAY
    ),
    HEAVY: (
        "The run's workflow did heavy work in the CI, and heavy work never runs there, on no branch and on no order, so"
        " no session runs it again, neither its failed jobs nor all of them. Instead run the test runs your change"
        " touches with `test.run`, after Review 1 and green light checks, and enter their rows with the repository's"
        " script; new visual baselines come from the script the repository names, also with `test.run`."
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


def workflow_file(path: object) -> str | None:
    """The file name in the `path` of a run (`PATH_RE`), None when it cannot be told: it is never shortened, so no word
    of a release in it is lost."""
    found = PATH_RE.fullmatch(path) if isinstance(path, str) else None
    return None if found is None else _text(found[1])


def facts(repo: str, run_id: int, run: Mapping[str, Any], *, own: bool) -> dict[str, Any]:
    """`rerun_target` of the run GitHub answered (module docstring); a missing head repository (a deleted fork's is
    `null`) counts as a fork."""
    head = run.get("head_repository")
    name = head.get("full_name") if isinstance(head, Mapping) else None
    event = run.get("event")
    return {
        "repo": repo,
        "run_id": run_id,
        "own": own,
        "fork": not isinstance(name, str) or name.lower() != repo.lower(),
        "event": event if isinstance(event, str) and EVENT_RE.fullmatch(event) else None,
        "branch": _text(run.get("head_branch")),
        "workflow": workflow_file(run.get("path")),
    }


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
