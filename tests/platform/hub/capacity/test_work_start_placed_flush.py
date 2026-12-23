"""U-HUB-capacity (ADR-1191 section 4, `agent_hub.capacity.starts` "No wait for the disk", V23 of
docs/platform/hub-call-inventory/): how a work start of ML-18 (`agent_hub.workplace.store`) commits.

A placement commits without waiting for the flush of the write-ahead log, as every work start does; the end of a
placement that has not started - by the close of its ticket (`work.close`) or by its withdrawal once the switch
`work_vm_anywhere` is off (`work.withdraw`) - waits for it, because its target deletes the VM. The scene and the
switches are those of `test_work_start_placed.py`; `Committed` of `test_work_start_flush.py` reads the setting
`synchronous_commit` and the request's mark at the end of `starts.dispatch`."""

from __future__ import annotations

import pytest

from agent_hub.workplace import store as work
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start_disk import child
from tests.platform.hub.capacity.test_work_start_flush import Committed
from tests.platform.hub.capacity.test_work_start_placed import (  # noqa: F401 - the fixtures `scene` and `switches`
    FULL,
    placements,
    poll,
    scene,
    switched_off,
    switches,
)


def test_a_placement_commits_without_the_wait_and_its_close_waits(
    scene: Moves,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, session = scene.task(state="working")
    scene.desk.online(scene.short, FULL)
    committed = Committed(scene, monkeypatch)
    assert poll(scene, session)["state"] == "placed"
    assert poll(scene, session, action="close") == {"state": "closed"}
    assert poll(scene, session, action="close") == {"state": "closed"}
    assert placements(scene, session)[0][1:3] == ("cancelled", "released")
    assert committed.settings == [("off", True), ("on", False), ("off", True)]
    assert committed.admitted == [True, False, True]


def test_the_withdrawal_of_a_placement_waits_for_the_disk(
    scene: Moves,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task, session = scene.task(state="working")
    sub = child(scene, task, session)
    scene.desk.online(scene.short, FULL)
    assert poll(scene, sub, 2)["state"] == "placed"
    committed = Committed(scene, monkeypatch)
    with switched_off(scene):
        assert poll(scene, sub, 2) == {"state": "waiting"}
        assert poll(scene, sub, 2) == {"state": "waiting"}
    assert placements(scene, sub) == [(scene.room.id, "cancelled", work.WITHDRAWN)]
    assert committed.settings == [("on", False), ("off", True)]
