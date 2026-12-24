"""U-HUB-contexts (ADR-2032, switch `pr_outcomes_book`): the assignment of `GET /v1/device/pr-watch` names for every
link whose state the hub's reader serves that the hub covers its outcome (`covered`), with GitHub's time of a merge or
a close whatever the age of the reader's row (`covered_ended_at`), so the device's outcome round reads nothing of it at
GitHub (`agent_hub.contexts.watch._covered`, `agent_runner.contexts.outcomes`).

Red on the old state: the item named no coverage, `ended_at` only for a merge and only from a current row, so the device
read every close, every outdated row and every link that left its assignment at GitHub.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, PR_OUTCOMES_BOOK, Switches
from agent_hub.pulls.device_pull import FRESH_S
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import watched
from tests.platform.hub.contexts.test_pr_watch_pull import CoreOrg, bound, core_org

__all__ = ["core_org"]


@without_auto_fix
@pytest.mark.parametrize("state", ["merged", "closed"])
def test_an_end_is_covered_with_githubs_time_also_from_an_outdated_row(
    checkpoints: Checkpoints, core_org: CoreOrg, state: str
) -> None:
    """A merge and a close name GitHub's time in `covered_ended_at`, from a current and from an outdated row alike: an
    end the reader holds is the hub's word, and a reopen reaches the device as the open state of the same link."""
    repo_id, _updated = bound(checkpoints, core_org)
    old = checkpoints.outbox.hub.clock() - timedelta(seconds=FRESH_S + 60)
    merged_at, closed_at = (old, old) if state == "merged" else (None, old)
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.core_pull SET state = '{state}', read_at = %s, merged_at = %s, closed_at = %s WHERE repo_id = %s",
        old,
        merged_at,
        closed_at,
        repo_id,
    )
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["state"], pull["covered"], pull["covered_ended_at"]) == (state, True, format_time(old))
    assert ("ended_at" in pull, "served_until" in pull) == (False, False)  # nothing current to take an open state from


@without_auto_fix
def test_an_open_link_is_covered_and_its_state_served_until_the_hubs_time(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    _repo_id, updated = bound(checkpoints, core_org)
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["covered"], pull["covered_ended_at"]) == (True, None)
    assert pull["served_until"] == format_time(updated + timedelta(seconds=FRESH_S))


@without_auto_fix
def test_an_end_without_githubs_time_is_covered_without_one(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo_id)
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert (pull["state"], pull["covered"], pull["covered_ended_at"]) == ("closed", True, None)


@pytest.mark.parametrize(
    "switches", [Switches(LOCAL, frozenset(FEATURES) - {AUTO_FIX_CONFLICTS, PR_OUTCOMES_BOOK})], ids=["book-off"]
)
def test_without_the_switch_no_link_is_covered(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """The switch off: `covered` and `covered_ended_at` are absent, and the item is that of `rounds_from_hub` alone."""
    repo_id, _updated = bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'closed', closed_at = read_at WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    pull = entry["pull"]
    assert ("covered" in pull, "covered_ended_at" in pull, pull["ended_at"]) == (False, False, None)
