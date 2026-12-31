"""What the hub keeps of a workgroup's merge constraints for its newest settings event, and what repairs it (ADR-1316
D-7): the words of the `state` of `GET /v1/workgroups/{wg}/merge-constraints`, and the cause of every merge that waits
or is refused because the constraints are not `current`.

One cause has one word everywhere (`STATES`), and one sentence names it and its repair (`REPAIRS`):

- a link that waits `constraints_unjudged` carries `told` as its `detail` (`hub.auto_merge_state.reason_detail`) and
  the word as `code` of its audit row `pr.auto_merge`; that of a pull request without a link (`pr.merge_held`) as
  `cause`;
- a refused merge request keeps the code of `BLOCKERS` behind `merge_criteria` in its `blockers`, answered with the
  sentence (`agent_hub.merging.requests.REASON_TEXTS`);
- the tree of the merge conditions names it in the value `state` of the entry `criteria_kept`
  (`agent_hub.mergepolicy.tree`).

A leaf: it imports nothing of the hub, so every area that names a cause reads the same words.
"""

from __future__ import annotations

from collections.abc import Mapping

CURRENT, STALE, DISPUTED, UNPUBLISHED = "current", "stale", "disputed", "unpublished"
STATES = (CURRENT, STALE, DISPUTED, UNPUBLISHED)

COMMAND = "agent-platform wg settings publish --wg <wg_id>"
"""The command that publishes the newest settings' constraints again, without a new settings event."""
_PUBLISH = f"run \"{COMMAND}\" or publish them on the workgroup's settings page in the web app."
REPAIRS: Mapping[str, str] = {
    STALE: f"The merge rules of the workgroup's newest settings are not published: {_PUBLISH}",
    DISPUTED: "Two publications of the workgroup's newest merge rules differ: save the workgroup's settings again.",
    UNPUBLISHED: f"The workgroup's merge rules were never published: {_PUBLISH}",
}
"""The cause and its repair in one sentence of printable ASCII, at most 200 characters (`auto_merge_read_detail.message`
and the texts of `blockers`)."""
BLOCKERS: Mapping[str, str] = {state: f"merge_criteria_{state}" for state in REPAIRS}
"""The code a refused merge request keeps behind `merge_criteria` for the cause."""


def state_of(kept_seq: int | None, newest_seq: int | None, *, disputed: bool) -> str:
    """What the hub keeps for the newest settings event (`STATES`), from the `scope_seq` the kept constraints mirror
    (None: none kept), the newest settings event's (None or 0: none) and whether the kept ones are disputed. A dispute
    is one of its own event: constraints of an older event are `stale` whatever they were."""
    newest_seq = newest_seq or 0
    if kept_seq is None:
        return STALE if newest_seq else UNPUBLISHED
    if kept_seq != newest_seq:
        return STALE
    return DISPUTED if disputed else CURRENT


def told(state: str) -> dict[str, str]:
    """The `detail` of a merge that waits for the constraints (`auto_merge_read_detail`): the cause as `code`, the
    sentence that names the repair as `message`."""
    return {"code": state, "message": REPAIRS[state]}
