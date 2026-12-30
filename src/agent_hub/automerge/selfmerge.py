"""The hub merges every finished pull request of an admin by itself (switch `hub_self_merge`; KONZEPT E-60, supplement
of 2026-12-24; docs/pull-request-lifecycle.md, "The hub merges by itself").

While the switch is on:

- **Only an admin's** (the owner's decision of 2026-12-26, `agent_hub.automerge.admins`): the pull request comes from a
  task of an admin of the organization, or an admin's merge order covers it. Every other one waits `not_admin` for a
  person, whatever the switch, the link's setting or the task's mode say.
- **No class is needed.** A head in no class of ADR-1276 merges once every other condition holds, exactly as under a
  person's merge order (ADR-1433): `conditions.Conditions.self_merge`, set wherever the hub reads a link's or a
  request's conditions (`agent_hub.automerge.store`, `agent_hub.mergepolicy.engine`, `agent_hub.prflow.facts`). The
  class stays in the facts and in the audit as information.
- **A finished draft leaves draft by itself.** The hub's own pass (`agent_hub.automerge.hubdecide`) also decides drafts
  and keeps the Ready it wants (`agent_hub.automerge.store`, "Ready"), so no device's report is needed for it.
- **At once** (the same decision): the reviews of exactly the head say that the work is finished, so neither a session
  that still works nor a prompt that waits for its delivery holds the draft or the merge. A new commit starts the
  conditions anew, since both reviews name exactly one head.
- **Review 2 follows the merge** where an admin's release of the pull request or of its task, or the organization's
  setting for the repository and the base, says so (`review2_after`, `agent_hub.automerge.mergerules`; ADR-1153,
  amendments of 2026-12-24, 2026-12-26, 2026-12-27 and 2026-12-30): such a pull request merges once Review 1 is clean
  and the light checks are green at its head, also while Review 2 still runs. As soon as any review of the head records
  a merge blocker it holds Ready and the merge (`conditions.review2_holds`, `agent_hub.merging.executor`). The merge
  leaves the obligation of ADR-1153 decision 4 (`agent_hub.tasks.obligations`) on the task until Review 2 exists.

What holds a merge back stays as it is: a person's draft hold, the setting `off` of a link, the merge freeze, the
workgroup's switch and every condition of `conditions.CHECKS` but the class.

`bind` keeps the switch for the parts that have no switches of their own at hand, set at the hub's start
(`agent_hub.app`); `on` reads it, from memory.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.automerge import mergerules
from agent_hub.features import HUB_SELF_MERGE

_BOUND = [False]
"""The switch `hub_self_merge` of this process (`bind`)."""


def bind(switches: Any) -> None:
    """Keep the switch `hub_self_merge` of the hub's features (`on`); at the hub's start and in tests."""
    _BOUND[0] = bool(switches.enabled(HUB_SELF_MERGE))


def on() -> bool:
    """Whether the switch `hub_self_merge` is on in this process (`bind`); no statement."""
    return _BOUND[0]


def review2_after(facts: Mapping[str, Any] | None, base: str) -> bool:
    """Whether Review 2 follows the hub's merge of a pull request into `base` (module docstring), by the setting as the
    statement that read its kept `facts` found it (`holds.FACTS`, `mergerules.FACT`): only while the switch is on, and
    never without facts."""
    return on() and mergerules.follows(facts, base)
