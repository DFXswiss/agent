"""E-87 / ADR-1191 for the release of rules documents a person's hosted orchestrator passes on (ADR-4767):
`POST /v1/device/operations` with `github.release_rules` - the release, its repetition, a refused one and the one of a
session that may not ask - within the maximum, each single request and each statement, its hold of the person's row
before the audit lock included.

The volume is the one of the same release in the browser (`tests/platform/hub/personacts/test_person_acts_timing.py`).

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.personacts import rulesops
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations import test_release_rules as scene
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_release_rules import ASKED, NAME, NUMBER, orchestrator
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, REGISTER, Clock
from tests.platform.hub.personacts.support import Acts
from tests.platform.hub.personacts.test_person_acts_timing import FACTS, RELEASED_ROWS, RELEASES, _seed
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

RUNS = 15
acts = scene.acts


@pytest.mark.timing
def test_the_release_in_a_registration_stays_below_the_maximum(
    ops: Ops, acts: Acts, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, (_task, other) = orchestrator(ops), ops.session()
    _seed(acts.checkpoints, owner, migrated_db, acts.device, name=NAME, number=NUMBER, more=FACTS + ";" + RELEASES)
    quiet(migrated_db, *RELEASED_ROWS)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    for run in range(RUNS):
        head = f"{run + 1:040x}"
        for table in ("core_pull", "core_pull_facts"):
            owner.execute(f"UPDATE hub.{table} SET head_sha = %s WHERE number = %s", (head, NUMBER))
        asked = {rulesops.FIELD: ASKED | {"head_sha": head}}
        given = ops.request(session, rulesops.TYPE) | asked
        stale = ops.request(session, rulesops.TYPE) | {rulesops.FIELD: ASKED | {"head_sha": "f" * 40}}
        denied = ops.request(other, rulesops.TYPE) | asked
        released = clock(f"{REGISTER} release", partial(ops.register, given))[rulesops.ANSWER]
        assert released["head_sha"] == head, released
        assert clock(f"{REGISTER} release again", partial(ops.register, given))[rulesops.ANSWER] == released
        refused = clock(f"{REGISTER} release refused", partial(ops.register, stale))
        assert refused[rulesops.ANSWER]["reason"] == "stale_head"
        assert clock(f"{REGISTER} release denied", partial(ops.register, denied))["state"] == "denied"
    statements = [kept for kept in figures.snapshot().statements if kept.owner == REGISTER]
    assert statements
    for call, ms in sorted(clock.ms.items()):
        line = f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
