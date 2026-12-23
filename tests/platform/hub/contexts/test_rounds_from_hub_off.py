"""U-HUB-contexts (ADR-2032): with the switch `rounds_from_hub` off, the assignment of `GET /v1/device/pr-watch` is
exactly as before: the `pull` of an item names no `ended_at`, so a device's outcome round reads every pull request at
GitHub as before; the mark of the title and text holds the base tip with the switch on and off (ADR-2032 leaves it
alone). The switched-on assignment is tested in `test_pr_watch_pull.py` (the test hub's own state)."""

from __future__ import annotations

import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.features import AUTO_FIX_CONFLICTS, FEATURES, LOCAL, ROUNDS_FROM_HUB, Switches
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report, watched
from tests.platform.hub.contexts.test_pr_watch_pull import BASE, HEAD, CoreOrg, bound, core_org, named

pytestmark = pytest.mark.parametrize(
    "switches", [Switches(LOCAL, frozenset(FEATURES) - {AUTO_FIX_CONFLICTS, ROUNDS_FROM_HUB})], ids=["rounds-off"]
)
__all__ = ["core_org"]


def test_switched_off_the_item_is_as_before(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    repo_id, updated = bound(checkpoints, core_org)
    (entry,) = watched(checkpoints)["items"]
    assert "ended_at" not in entry["pull"]
    mark = hub_watch.text_mark(HEAD, "develop", updated, BASE)
    assert entry["pull"]["text_mark"] == mark
    assert report(checkpoints, item(text=[], pull=named(text_mark=mark)))[0] == 200
    assert watched(checkpoints)["items"][0]["pull"]["text_due"] is False
    # a base that moves makes the text due again, as with the switch on
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.core_pull SET mergeable_base_sha = '{'e' * 40}' WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["text_due"], "ended_at" in entry["pull"]) == (True, False)
    # an end names no time either: the device reads the pull request itself
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = read_at WHERE repo_id = %s", repo_id
    )
    (entry,) = watched(checkpoints)["items"]
    assert (entry["pull"]["state"], "ended_at" in entry["pull"]) == ("merged", False)
