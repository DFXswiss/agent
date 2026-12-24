"""U-HUB-cistart-records: the start of the light checks a Review 1 record queues outside the core repositories
(docs/platform/pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories";
`agent_hub.cistart.records`, migration `20261224090000_ci_start_record`).

A clean Review 1 record of a pull request the organization does not list queues one open start of its head for the
device that registered it, in the record's transaction, while `pull_records` and `pull_records_all_repositories` are
on; nothing for a Review 2, for a merge blocker, with either switch off or once a start of the head is open. That device
alone reads and ends it, once; a pushed-over head reads `not_the_head`. A person's read of the CI controller never
names it. The routes `GET /v1/device/light-starts` and `POST /v1/device/light-starts/{start}` answer the device that
registered the record; with `pull_records_all_repositories` off neither exists (`404`), with `pull_records` off the
read answers none."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.cistart import records, store
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.records.store import Finding
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed
from tests.platform.hub.records.test_outside_routes import Outside


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


class Switches:
    """The hub's switches with `off` off and every other on."""

    def __init__(self, *off: str) -> None:
        self.off = frozenset(off)

    def enabled(self, name: str) -> bool:
        return name not in self.off


ON = Switches()
DEVICE, OTHER = UUID(uuid7()), UUID(uuid7())


def _queue(
    desk: Desk, pull: Outside, found: Any, switches: Switches = ON, seconds: int = 2, device: UUID = DEVICE
) -> UUID | None:
    operation = UUID(uuid7())
    with desk.hub.pool.connection() as connection, connection.transaction():
        return records.queue(
            connection,
            found.record,
            switches=switches,
            now=pull.seed.now + timedelta(seconds=seconds),
            operation=operation,
            device=device,
        )


def _open(desk: Desk, pull: Outside, device: UUID = DEVICE, seconds: int = 3) -> dict[str, Any]:
    with desk.hub.pool.connection() as connection:
        return records.open_starts(connection, device, pull.seed.now + timedelta(seconds=seconds))


def _end(desk: Desk, pull: Outside, start: UUID, outcome: str, reason: str | None, device: UUID = DEVICE) -> Any:
    with desk.hub.pool.connection() as connection, connection.transaction():
        return records.end(connection, device, start, outcome, reason, now=pull.seed.now + timedelta(seconds=4))


def test_a_clean_review_1_record_queues_one_start_for_its_device(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    start = _queue(desk, pull, pull.review(1))
    assert start is not None
    listed = _open(desk, pull)
    assert listed["cut"] is False
    assert [item["id"] for item in listed["starts"]] == [str(start)]
    assert listed["starts"][0]["head_sha"] == SHA_A
    assert listed["starts"][0]["task_id"] == str(pull.task)
    assert _open(desk, pull, OTHER)["starts"] == []
    with desk.hub.pool.connection() as connection:
        row = connection.execute(
            "SELECT origin, actor_id, checks, for_device, state FROM hub.ci_start WHERE id = %s", (start,)
        ).fetchone()
        audited = connection.execute(
            "SELECT actor_kind, detail ->> 'event' FROM hub.audit WHERE action = 'pr.ci_start' AND target_id = %s",
            (str(start),),
        ).fetchall()
    assert row == ("record", None, [], DEVICE, "open")
    assert audited == [("hub", "queued")]


@pytest.mark.parametrize(
    "switches",
    [Switches(features.PULL_RECORDS_ALL_REPOSITORIES), Switches(features.PULL_RECORDS)],
    ids=["all-repositories-off", "pull-records-off"],
)
def test_nothing_is_queued_with_a_switch_off(desk: Desk, seed: Seed, switches: Switches) -> None:
    pull = Outside(desk, seed)
    assert _queue(desk, pull, pull.review(1), switches) is None
    assert _open(desk, pull)["starts"] == []


def test_a_review_2_or_a_merge_blocker_queues_nothing(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    assert _queue(desk, pull, pull.review(1, Finding("merge_blocker", "security"))) is None
    assert _queue(desk, pull, pull.review(2, seconds=3)) is None
    assert _open(desk, pull)["starts"] == []


def test_the_device_ends_a_start_once_and_another_device_finds_none(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    start = _queue(desk, pull, pull.review(1))
    assert start is not None
    with pytest.raises(HubError) as other:
        _end(desk, pull, start, "taken", None, device=OTHER)
    assert other.value.code == "not_found"
    assert _end(desk, pull, start, "refused", "workflow_changed") == {"state": "refused"}
    assert _end(desk, pull, start, "refused", "workflow_changed") == {"state": "refused"}  # the lost answer
    with pytest.raises(HubError) as ended:
        _end(desk, pull, start, "taken", None)
    assert ended.value.detail == {"reason": "ended"}
    assert _open(desk, pull)["starts"] == []


def test_a_pushed_over_head_reads_not_the_head(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    start = _queue(desk, pull, pull.review(1))
    assert start is not None
    assert pull.note(SHA_B, seconds=3)
    assert _open(desk, pull, seconds=4)["starts"] == []
    with pytest.raises(HubError) as moved:
        _end(desk, pull, start, "taken", None)
    assert moved.value.detail == {"reason": "not_the_head"}


def test_the_controller_never_reads_a_start_of_a_record(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    start = _queue(desk, pull, pull.review(1))
    since = pull.seed.now - timedelta(hours=1)
    with desk.hub.pool.connection() as connection:
        rows = connection.execute(store.OPEN_OF_WGS, ([str(pull.wg)], since, 100)).fetchall()
        one = connection.execute(store.ONE, (start, [str(pull.wg)])).fetchone()
    assert all(row[0] != start for row in rows)
    assert one is None


LIGHT = "/v1/device/light-starts"


def _device(desk: Desk) -> UUID:
    return UUID(str(desk.scene.device.id))


def test_the_routes_answer_the_device_that_registered_the_record(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    start = _queue(desk, pull, pull.review(1), device=_device(desk))
    assert start is not None
    mine, other = desk.client(desk.scene.device), desk.client(desk.scene.other_device)
    desk.hub.clock.advance(1)  # no two signed requests carry the same time
    listed = mine.get(LIGHT)
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["starts"]] == [str(start)]
    desk.hub.clock.advance(1)
    assert other.get(LIGHT).json() == {"starts": [], "cut": False}
    desk.hub.clock.advance(1)
    refused = other.post(f"{LIGHT}/{start}", json={"outcome": "taken", "reason": None}, extensions=NOT_CONTRACT)
    assert refused.status_code == 404, refused.text
    desk.hub.clock.advance(1)
    ended = mine.post(f"{LIGHT}/{start}", json={"outcome": "taken", "reason": None})
    assert (ended.status_code, ended.json()) == (200, {"state": "taken"})
    desk.hub.clock.advance(1)
    unfit = mine.post(f"{LIGHT}/{start}", json={"outcome": "taken", "reason": "unknown_check"}, extensions=NOT_CONTRACT)
    assert unfit.status_code == 400, unfit.text
    desk.hub.clock.advance(1)
    assert mine.get(LIGHT).json() == {"starts": [], "cut": False}


@pytest.mark.parametrize("switches", [without(features.PULL_RECORDS_ALL_REPOSITORIES)], ids=["all-repositories-off"])
def test_with_the_switch_off_neither_route_exists(desk: Desk) -> None:
    client = desk.client(desk.scene.device)
    desk.hub.clock.advance(1)
    assert client.get(LIGHT, extensions=NOT_CONTRACT).status_code == 404
    desk.hub.clock.advance(1)
    body = {"outcome": "taken", "reason": None}
    assert client.post(f"{LIGHT}/{uuid7()}", json=body, extensions=NOT_CONTRACT).status_code == 404


@pytest.mark.parametrize("switches", [without(features.PULL_RECORDS)], ids=["pull-records-off"])
def test_with_the_records_off_the_read_answers_none(desk: Desk) -> None:
    desk.hub.clock.advance(1)
    assert desk.client(desk.scene.device).get(LIGHT).json() == {"starts": [], "cut": False}


def test_a_registered_clean_review_1_queues_the_start_for_the_registering_device(
    checkpoints: Checkpoints, fleet: Fleet
) -> None:
    """The registration of `review.verdict` (`POST /v1/device/operations`) stores the record and, in its transaction,
    the start for the device that registered it with that operation; a Review 2 of the head queues none."""
    ops = Ops(checkpoints.outbox, fleet)
    _task, session = ops.session()
    head = "c" * 40
    created = done(ops, session, "github.create_pull_request")
    pull = {"repo": "example-org/measured", "number": 1, "head_sha": head}
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    body = verdict(ops, session, repo=pull["repo"], number=1, head_sha=head, findings=[{"class": "hint"}])
    assert told(ops.register(body).json()) == ACCEPTED
    second = verdict(ops, session, repo=pull["repo"], number=1, head_sha=head, run=2, findings=[{"class": "hint"}])
    assert told(ops.register(second).json()) == ACCEPTED
    rows = ops.desk.rows("SELECT operation_id, for_device, origin, state FROM hub.ci_start WHERE head_sha = %s", head)
    assert [tuple(str(value) for value in row) for row in rows] == [
        (str(body["operation_id"]), str(ops.device.id), "record", "open")
    ]
