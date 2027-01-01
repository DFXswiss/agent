"""U-HUB-models (ADR-1963 section 2, the coordinator's decision of 2026-12-22, option (b)): the writes that move
prepared candidate lists announce them after their commit (`candidate_rows.moved`, signal `access.candidate_rows`), the
notification worker builds exactly those lists right after the answer (`candidate_rows.after_answer`), a failure of the
worker is logged and the job `access.candidate_rows` repairs it.

The worker of the module is swapped for a recorder that runs each queued piece of work at once on the test's thread
and notes what it saw: the write's commit is visible to it on a connection of its own."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import orchestrator
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.db.pool import transaction
from agent_hub.models import candidate_rows, jobs
from agent_hub.orgs.logs import platform_state
from agent_hub.platform import log as platform_log_module
from agent_hub.scheduler import settings
from agent_hub.subscriptions import verdict
from tests.platform.hub.models.candidate_support import key_of, owners, seed
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_summary_org import _platform as platform_log
from tests.platform.hub.orgs.support import PlatformLog


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


class Recorder:
    """The notification worker of `candidate_rows` in a test: runs each queued piece at once with the hub's context and
    keeps the organization's log head as a connection of its own reads it at that moment (`heads`)."""

    def __init__(self, keys: Keys) -> None:
        self.keys = keys
        self.heads: list[int] = []
        self.done: list[int] = []

    def queue(self, work: Callable[[Any], None]) -> None:
        self.heads.append(int(self.keys.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", self.keys.org)[0][0]))
        work(self.keys.hub)


@pytest.fixture
def recorder(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> Recorder:
    found = Recorder(keys)
    monkeypatch.setattr(candidate_rows, "worker", found)
    real = candidate_rows.after_answer

    def counted(ids: Any, context: Any) -> int:
        done = real(ids, context)
        found.done.append(done)
        return done

    monkeypatch.setattr(candidate_rows, "after_answer", counted)
    return found


def _read(keys: Keys) -> candidate_rows.Prepared:
    with transaction(keys.hub.pool) as connection:
        return candidate_rows.read(connection, UUID(keys.org), None, keys.hub.clock(), key_of(keys))


def _judged(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    count = [0]
    real = verdict.judged

    def judged(*args: Any, **kwargs: Any) -> Any:
        count[0] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(verdict, "judged", judged)
    return count


def test_a_committed_append_of_the_organization_s_log_has_its_lists_built_right_after_the_answer(
    keys: Keys, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route of the organization's log (`POST /v1/orgs/{org}/log`) announces the moved lists after its commit: the
    worker sees the new head and builds the list, so the next decision's read judges nothing."""
    seed(keys, owners(keys, 2), 4)
    _read(keys)
    scene = keys.bill.scene
    before = int(keys.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", keys.org)[0][0])
    scene.draft.add("role", scene.admin, subject=scene.reader.id, role="admin")
    response = scene.draft.post(scene.admin)
    assert response.status_code == 200, response.text
    assert recorder.heads == [before + 1]  # the worker ran after the commit: it read the new head
    assert recorder.done == [1]
    count = _judged(monkeypatch)
    _read(keys)
    assert count == [0]


def test_an_append_that_rolls_back_announces_nothing(
    keys: Keys, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An append whose transaction fails after its entries were written rolls back: no signal, nothing queued."""
    seed(keys, owners(keys, 1), 2)
    _read(keys)
    scene = keys.bill.scene
    before = keys.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", keys.org)

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("after the entries were written")

    monkeypatch.setattr(orchestrator, "revoke_unfit", failing)
    scene.draft.add("role", scene.admin, subject=scene.reader.id, role="admin")
    response = scene.draft.post(scene.admin)
    assert response.status_code == 503, response.text  # the route failed: `unavailable`
    assert keys.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", keys.org) == before
    assert recorder.heads == []
    assert recorder.done == []


@pytest.mark.parametrize("kind", ["org", "owner", "record", "platform"])
def test_the_worker_builds_exactly_the_lists_the_write_moved(
    keys: Keys, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    holders = owners(keys, 2)
    records = seed(keys, holders, 4)
    platform_log(keys, operators=(), granted=False)
    assert jobs.candidate_rows_pass(keys.hub) == 2  # both modes of the organization
    read: list[tuple[str, bool]] = []
    real = candidate_rows.read

    def spied(connection: Any, org: UUID, platform: Any, now: Any, key: Any) -> Any:
        read.append((str(org), platform is not None))
        return real(connection, org, platform, now, key)

    monkeypatch.setattr(candidate_rows, "read", spied)
    ids: dict[str, Any] = {"org": UUID(keys.org), "owner": UUID(holders[1]), "record": records[0], "platform": 1}
    candidate_rows.moved(**{kind: ids[kind]})
    expected = {
        "org": [(keys.org, False), (keys.org, True)],
        "owner": [(keys.org, False), (keys.org, True)],
        "record": [(keys.org, False), (keys.org, True)],
        "platform": [(keys.org, True)],
    }
    assert read == expected[kind]
    assert recorder.done == [len(expected[kind])]
    # an owner with no record in any list moves nothing
    read.clear()
    candidate_rows.moved(owner=UUID(owners(keys, 2)[1]))
    assert read == []


def test_a_failure_of_the_worker_is_logged_and_the_job_repairs_it(
    keys: Keys, recorder: Recorder, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    holders = owners(keys, 1)
    seed(keys, holders, 3)
    _read(keys)
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 2, now())", holders[0]
    )
    real = candidate_rows.read

    def failing(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(candidate_rows, "read", failing)
    caplog.set_level(logging.WARNING, logger="agent_hub.models")
    candidate_rows.moved(owner=UUID(holders[0]))
    assert recorder.done == [0]
    assert "access.candidate_rows signal_failed ids=['owner'] error=RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text
    monkeypatch.setattr(candidate_rows, "read", real)
    assert jobs.candidate_rows_pass(keys.hub) == 1
    count = _judged(monkeypatch)
    _read(keys)
    assert count == [0]


def test_the_signal_is_subscribed_by_the_models_area() -> None:
    from agent_hub.models import lists, signals  # noqa: PLC0415 - the subscribers of the area

    # the stored model lists the write concerns are computed again as well (ADR-5092)
    assert signals.SUBSCRIBERS[candidate_rows.SIGNAL] == [candidate_rows.on_moved, lists.on_moved]


def test_a_committed_platform_log_append_has_the_platform_lists_built_right_after_the_answer(
    keys: Keys, recorder: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route of the platform log (`POST /v1/platform/log`) announces the moved lists after its commit; a refused
    append announces nothing. The scene's devices announce no feature of the platform log; its feature check is not
    what this test is about."""
    monkeypatch.setattr(platform_log_module, "_require_feature", lambda *_args, **_kwargs: None)
    seed(keys, owners(keys, 1), 2)
    log = PlatformLog()
    log.add("root", pub=b64u_encode(log.root.public_key().public_bytes_raw()))
    response = keys.hub.root.post("/v1/platform/log", json={"expected_seq": 0, "entries": log.entries})
    assert response.status_code == 200, response.text
    assert recorder.done == [0]  # no list of the platform mode yet
    assert jobs.candidate_rows_pass(keys.hub) == 2
    log.add("role_grant", subject=keys.bill.scene.writer.id, role="operator")
    stale = keys.hub.root.post("/v1/platform/log", json={"expected_seq": 0, "entries": log.entries[1:]})
    assert stale.status_code == 409, stale.text
    assert recorder.done == [0]
    response = keys.hub.root.post("/v1/platform/log", json={"expected_seq": 1, "entries": log.entries[1:]})
    assert response.status_code == 200, response.text
    assert recorder.done == [0, 1]
    count = _judged(monkeypatch)
    with transaction(keys.hub.pool) as connection:
        state = platform_state(connection, keys.hub.config.platform_root_key)
        candidate_rows.read(connection, UUID(keys.org), state, keys.hub.clock(), key_of(keys))
    assert count == [0]
