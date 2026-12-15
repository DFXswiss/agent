"""The facts of `github.workflow_dispatch` the runner reads for the hub, and the hub's decision it carries out (ADR-1259
section 3; rule E-76, ADR-820).

Whether the branch `ref` belongs to an open pull request of the session's own task is the **hub's** decision
(`agent_hub.operations.dispatch`, check H4c of the registration), made from its own links of the task (`hub.pr_link`),
never from this device's operation records. The hub never sees the parameters and does not read GitHub, so the
pre-check (`dispatch.check`) reads the open pull requests whose head is the branch of the repository itself and names
them in the registration as link tags (`registration`): `crypto.context.pr_link_tag` of the repository and the number
under the workgroup's current epoch, the tag a device registers a link with (`contexts.prlinks`). The runner refuses
nothing by this rule; a branch without such a pull request is named with no tag, and the hub refuses.

- `hub_takes_facts(desired)`: the hub takes `dispatch_pull` (`limits.api` `HUB_API` or more); towards an older hub the
  registration names none, the hub decides nothing, and the executor carries nothing out (`carried_out`).
- `registration(...)`: `dispatch_pull` of the registration, `{epoch, tags}`.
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


def hub_takes_facts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `dispatch_pull` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


def registration(repo: str, numbers: Iterable[int], *, workgroup_key: bytes, epoch: int) -> dict[str, Any]:
    """`dispatch_pull` of the registration: the epoch and the link tag of each pull request (module docstring)."""
    key = crypto_context.pr_link_key(workgroup_key)
    return {"epoch": epoch, "tags": [crypto_context.pr_link_tag(key, repo, number) for number in numbers]}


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
