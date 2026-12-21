"""The facts of `github.workflow_dispatch` the runner reads for the hub, and the hub's decision it carries out (ADR-1259
section 3; rule E-76, ADR-820).

Whether the branch `ref` belongs to an open pull request of the session's own task is the **hub's** decision
(`agent_hub.operations.dispatch`, check H4c of the registration), made from its own links of the task (`hub.pr_link`),
never from this device's operation records. The hub never sees the parameters and does not read GitHub, so the
pre-check (`dispatch.check`) reads the open pull requests whose head is the branch of the repository itself and names
them in the registration as link tags (`registration`): `crypto.context.pr_link_tag` of the repository and the number
under the workgroup's current epoch, the tag a device registers a link with (`contexts.prlinks`). The runner refuses
nothing by this rule; a branch without such a pull request is named with no tag, and the hub refuses.

Whether the workflow may run as the branch holds it is the hub's decision as well: the pre-check names the fact
`workflow` - the file on the head is one the repository's default branch held as its own state (`SAME`), one the
branch changed or a state the default branch never held (`CHANGED`), or one the branch added (`NEW`) - and the hub
refuses `CHANGED`, `NEW` and a missing or unknown value. A refusal of H4c answers its reason (`dispatch_pull:
{refused}`, `parse_refused`), so the session reads the sentence of that reason (`sentence`): `NOT_OWN`,
`WORKFLOW_CHANGED`, `WORKFLOW_NEW` or `LIGHT_REFUSED`.

A light check of the CI gate (`agent_runner.operations.contract.light`, ADR-1478) is the fact `light`: the hub admits it
only for a task in the working mode `coordinator` while its switch is on, and refuses it otherwise with the reason
`light_not_coordinated` (ADR-902: every other session gets its light checks from the gate after Review 1).

- `hub_takes_facts(desired)`: the hub takes `dispatch_pull` (`limits.api` `HUB_API` or more); towards an older hub the
  registration names none, the hub decides nothing, and the executor carries nothing out (`carried_out`).
- `registration(...)`: `dispatch_pull` of the registration, `{epoch, tags, workflow?, light?}` (`workflow` only when
  the pre-check read it: not for a branch without a pull request; `light` only for a pair of `$defs/light`, ADR-1478).
- `parse(value)`: the hub's answer `dispatch_pull` `{tag}` (`ValueError` for any other form; None when absent).
- `carried_out(operation)`: the executor's check that the hub decided - the tag the hub answered (kept with the checks
  under `DATA`) is one of the tags this registration reported; otherwise `upstream_error` with `decision_missing` and
  nothing is started. The device never falls back on its own records or a default.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from agent_runner.crypto import context as crypto_context
from agent_runner.operations.failures import OperationFailed

TYPE = "github.workflow_dispatch"
DATA = "dispatch_pull"
"""The key of the facts in the pre-check data (the numbers), in the registration (`{epoch, tags}`), in the hub's answer
and in the operation's `checked` (the tag the hub matched)."""
HUB_API = 4
"""`limits.api` of a hub that takes `dispatch_pull` in a registration."""
TAG_RE = re.compile(r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")
NOT_OWN = (
    "The branch is not the head branch of an open pull request of this task in this repository:"
    " github.workflow_dispatch runs a workflow only on the head branch of a pull request this task opened or found"
    " with github.create_pull_request (not a fork's branch)."
)
NO_DECISION = (
    "decision_missing: the hub's answer named no pull request of this task for the branch (rule E-76); nothing was"
    " started."
)
WORKFLOW_CHANGED = (
    "The workflow file on the branch is no state {base} held: the branch changed it, or left {base} at a commit of a"
    " branch merged into it; merge {base} into the branch, or a person dispatches a changed workflow."
)
WORKFLOW_NEW = "The branch added the workflow file, which {base} does not have; a person dispatches a new workflow."
LIGHT_REFUSED = (
    "The light checks start only after Review 1 (ADR-902): the CI gate dispatches them once a Review 1 comment names"
    " the head. Only a task in the working mode coordinator starts them on push, while the hub has that switched on"
    " (ADR-1478)."
)
LIGHT = "light"
"""The key of the fact a light check of the CI gate (`contract.light`, ADR-1478) in the pre-check data and in the
registration's `dispatch_pull`: present, and true, only for such a pair."""
WORKFLOW = "workflow"
"""The key of the fact in the pre-check data and in the registration's `dispatch_pull`."""
BASE = "default_branch"
"""The key of the repository's default branch in the pre-check data (the sentences name it; it never leaves the
device)."""
SAME, CHANGED, NEW = "same", "changed", "new"
"""The values of the fact `workflow` (`contracts/api/device-operations.request.json`)."""
REFUSED_SENTENCES = {
    "not_own": NOT_OWN,
    "workflow_changed": WORKFLOW_CHANGED,
    "workflow_new": WORKFLOW_NEW,
    "light_not_coordinated": LIGHT_REFUSED,
}
"""The hub's reasons of a refusal of H4c (`dispatch_pull: {refused}` of a rejected answer) and their sentences."""


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `dispatch_pull` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def registration(
    repo: str,
    numbers: Iterable[int],
    *,
    workgroup_key: bytes,
    epoch: int,
    workflow: str | None = None,
    light: bool = False,
) -> dict[str, Any]:
    """`dispatch_pull` of the registration: the epoch, the link tag of each pull request, the fact `workflow` when
    the pre-check read it, and `light` only for a light check of the CI gate (module docstring), so the registration of
    every other dispatch stays as an older hub takes it."""
    key = crypto_context.pr_link_key(workgroup_key)
    facts: dict[str, Any] = {
        "epoch": epoch,
        "tags": [crypto_context.pr_link_tag(key, repo, number) for number in numbers],
    }
    if workflow is not None:
        facts[WORKFLOW] = workflow
    if light:
        facts[LIGHT] = True
    return facts


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `dispatch_pull` (`{refused}`), None when absent; `ValueError` otherwise."""
    if value is None:
        return None
    reason = value.get("refused") if isinstance(value, Mapping) and set(value) == {"refused"} else None
    if reason not in REFUSED_SENTENCES:
        raise ValueError("decision")
    return str(reason)


def sentence(reason: str | None, base: object) -> str:
    """The sentence of the hub's refusal of H4c: by its reason, `NOT_OWN` when an answer names none (only that
    refusal answered without one)."""
    template = REFUSED_SENTENCES[reason or "not_own"]
    return template.format(base=base if isinstance(base, str) else "the default branch")


def parse(value: object) -> str | None:
    """The tag of the hub's answer `dispatch_pull` (`api/device-operations.response.json`), None when absent."""
    if value is None:
        return None
    tag = value.get("tag") if isinstance(value, Mapping) and set(value) == {"tag"} else None
    if not isinstance(tag, str) or TAG_RE.fullmatch(tag) is None:
        raise ValueError("decision")
    return tag


def carried_out(checked: Mapping[str, Any] | None, registered: Mapping[str, Any] | None) -> None:
    """The hub decided this dispatch: its answer's tag (`checked[DATA]`) is one of the tags of the registration
    (`registered[DATA]["tags"]`); else `upstream_error` with `decision_missing` (module docstring)."""
    answered = (checked or {}).get(DATA)
    facts = (registered or {}).get(DATA)
    tags = facts.get("tags") if isinstance(facts, Mapping) else None
    if not isinstance(answered, str) or not isinstance(tags, list) or answered not in tags:
        raise OperationFailed("upstream_error", message=NO_DECISION)
