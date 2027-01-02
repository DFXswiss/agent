"""U-HUB-githubrequests (timing, ADR-5867, ADR-1191): every call of the general GitHub request stays within the maximum,
each single one, in the hub's process on a real PostgreSQL: its creation by the agent with full access, the central
executor's question directly before it sends, with the audit and the person's notice, and the answer with its outcome.

Volume: that of the person's acts (`personacts.test_person_acts_timing`) and `ROWS` permitted and answered requests of
the same person. Each kind of call is measured `CALLS` times after `WARM`; what a call needs is set up outside the
timer."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.githubrequests.support import KIND, PATH, Requests
from tests.platform.hub.personacts.support import ACCOUNT
from tests.platform.hub.personacts.test_person_acts_timing import _seed, _timer, _within
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.release.test_release_timing import _measure

PERMITTED = f"""
INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at, permitted_at)
SELECT {V7}, %(user)s, %(device)s, 'github.request', 'answered', '{{}}', t.at, t.at + interval '15 minutes', t.at
  FROM generate_series(1, %(rows)s) n CROSS JOIN LATERAL (SELECT %(now)s - n * interval '1 minute' AS at) t
"""


@pytest.fixture(autouse=True)
def unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """No limit of requests, from before the first request on: a bucket keeps the size it was made with."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)


@pytest.mark.timing
def test_every_request_to_github_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Requests(checkpoints)
    _seed(checkpoints, owner, migrated_db, scene.device, more=PERMITTED)
    timer = _timer(checkpoints, monkeypatch)
    # the addresses are written out: `scripts/measure_response_time.py` finds the test by them
    agent, executor = scene.own.actor.client, checkpoints.client(scene.device)
    current: dict[str, Any] = {}

    def seal() -> None:
        current["envelope"] = scene.sealed()

    def create() -> None:
        sent = agent.post("/v1/device-requests", json={"envelope": current["envelope"]})
        assert sent.status_code == 200, sent.text

    def created() -> None:
        seal()
        create()
        current["request"] = current["envelope"]["header"]["id"]

    def permit() -> None:
        body = {"method": "POST", "path": PATH, "account_id": ACCOUNT, "record_sig": scene.acts.record["sig"]}
        sent = executor.post(f"/v1/device/requests/{current['request']}/github-request", json=body)
        assert (sent.status_code, sent.json()) == (200, {"state": "send", "reason": None}), sent.text

    def permitted() -> None:
        created()
        permit()
        envelope = scene.sealer.response(scene.device, scene.own.actor, current["request"], KIND, final=True)
        current["answer"] = {"envelope": envelope, "outcome": "done"}

    def answer() -> None:
        sent = executor.post(f"/v1/device/requests/{current['request']}/responses", json=current["answer"])
        assert sent.status_code == 200, sent.text

    _within(
        {
            "POST device-requests (github.request)": _measure(timer, create, seal),
            "POST github-request (permits, audits and informs)": _measure(timer, permit, created),
            "POST device response with the outcome": _measure(timer, answer, permitted),
        }
    )
