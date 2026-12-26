"""U-HUB-subscriptions (rehearsal before the hub serves, ADR-2721, ADR-1191; `agent_hub.subscriptions.rehearsal`):
what `GET /v1/me/subscriptions/summary` reads is read once at the hub's start, with the statements of the request.
When it runs is `tests/platform/hub/db/test_pool.py`."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.http import timing
from agent_hub.orgs.logs import StoredLogInvalid
from agent_hub.subscriptions import rehearsal, stepcourse, steps, summary
from tests.platform.hub.models.steps_support import filled
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_step_course import _last_page, _Scene, _window


@pytest.fixture
def scene(keys: Keys) -> _Scene:
    """Every kind of row with its samples, the backfill done."""
    found = _Scene(keys, 7)
    found.first()
    filled(keys.hub)
    return found


def _run(keys: Keys, work: rehearsal.Rehearsal) -> None:
    """`work` on a connection that may change nothing."""
    with keys.hub.pool.connection() as connection:
        connection.read_only = True
        try:
            work(connection)
            connection.rollback()
        finally:
            connection.rollback()
            connection.read_only = None


def test_it_reads_every_person_with_a_session_and_every_subscription_in_every_length(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    people: list[UUID] = []
    records: list[tuple[int, UUID]] = []
    files: list[tuple[int, UUID, str]] = []
    read, record_parts, file_parts = summary.read, stepcourse.record_parts, stepcourse.file_parts

    def on_read(connection: Any, user: UUID, *args: Any, **kwargs: Any) -> Any:
        people.append(user)
        return read(connection, user, *args, **kwargs)

    def on_records(connection: Any, span: Any, grid: Any, ids: Any, owners: Any) -> Any:
        assert len(ids) <= rehearsal.PAGE
        assert set(owners) == {None}  # the rows of every owner, so those of a request for one of them too
        assert span.since == steps.kept_from(span.step, keys.hub.clock())
        records.extend((span.step, item) for item in ids)
        return record_parts(connection, span, grid, ids, owners)

    def on_files(connection: Any, span: Any, grid: Any, pairs: Any) -> Any:
        files.extend((span.step, *pair) for pair in pairs)
        return file_parts(connection, span, grid, pairs)

    monkeypatch.setattr(summary, "read", on_read)
    monkeypatch.setattr(stepcourse, "record_parts", on_records)
    monkeypatch.setattr(stepcourse, "file_parts", on_files)
    _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock))
    live = keys.rows("SELECT DISTINCT user_id FROM hub.browser_session WHERE ended_at IS NULL")
    assert live
    assert sorted(people) == sorted(row[0] for row in live)
    known = [row[0] for row in keys.rows("SELECT DISTINCT credential_id FROM hub.subscription_newest")]
    assert len(known) > rehearsal.PAGE
    assert sorted(records) == sorted((length, item) for length in steps.STEPS for item in known)
    pairs = keys.rows("SELECT DISTINCT device_id, label FROM hub.operator_newest")
    assert sorted(files) == sorted((length, *pair) for length in steps.STEPS for pair in pairs)


def test_it_stops_at_its_bound_of_persons(keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    del scene
    people: list[UUID] = []
    monkeypatch.setattr(rehearsal, "PEOPLE", 1)
    monkeypatch.setattr(summary, "read", lambda _connection, user, *_args, **_kwargs: people.append(user))
    _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock))
    assert len(people) == 1


def test_a_request_sends_no_read_the_rehearsal_did_not_send(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statements of the request with a course, by their shapes: every table one of them reads was read by the
    rehearsal; what is left are the request's own writes (its nonce, the record of its read) and session settings."""
    sent: list[timing.Shape] = []
    statement = timing.TIMINGS.statement

    def on_statement(owner: str, shape: timing.Shape, seconds: float) -> None:
        sent.append(shape)
        statement(owner, shape, seconds)

    monkeypatch.setattr(timing.TIMINGS, "statement", on_statement)
    _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock))
    rehearsed = {shape.digest for shape in sent}
    assert rehearsed
    sent.clear()
    params = {"names": scene.query["names"], **_window(keys.hub.clock(), 86_400, 300)}
    _last_page(scene.writer, params)
    left = {shape.text for shape in sent if shape.digest not in rehearsed}
    reads = {text for text in left if text.lstrip().upper().startswith(("SELECT", "WITH")) and " hub." in text}
    assert reads == set(), reads


def test_it_ends_at_its_limit_and_says_so(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With its time used up no further person or subscription is read; the hub opens all the same."""
    del scene
    people: list[UUID] = []
    monkeypatch.setattr(summary, "read", lambda _connection, user, *_args, **_kwargs: people.append(user))
    with caplog.at_level(logging.WARNING, logger="agent_hub.subscriptions"):
        _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock, limit=0.0))
    assert people == []
    assert "ended at its limit" in caplog.text


@pytest.mark.parametrize("read", ["record_parts", "file_parts"])
def test_it_ends_at_its_limit_between_the_pages_of_the_course(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, read: str
) -> None:
    """Its time is used up by the first page of the subscriptions, or of the token files: that page is read in every
    length, and no further one."""
    del scene
    now = [0.0]
    pages: list[int] = []
    real = getattr(stepcourse, read)

    def slow(connection: Any, span: Any, *args: Any) -> Any:
        now[0] = 1000.0
        pages.append(span.step)
        return real(connection, span, *args)

    monkeypatch.setattr(rehearsal, "PAGE", 1)
    monkeypatch.setattr(rehearsal, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(stepcourse, read, slow)
    with caplog.at_level(logging.WARNING, logger="agent_hub.subscriptions"):
        _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock))
    assert pages == list(steps.STEPS)
    assert "ended at its limit" in caplog.text


def test_a_platform_log_that_does_not_verify_leaves_the_courses_to_read(
    keys: Keys, scene: _Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored log that does not verify is answered by the requests; the rehearsal goes on with the rest."""
    del scene

    def invalid(*_args: Any) -> Any:
        raise StoredLogInvalid("the stored platform log does not verify")

    records: list[UUID] = []
    record_parts = stepcourse.record_parts

    def on_records(connection: Any, span: Any, grid: Any, ids: Any, owners: Any) -> Any:
        records.extend(ids)
        return record_parts(connection, span, grid, ids, owners)

    monkeypatch.setattr(rehearsal, "platform_state", invalid)
    monkeypatch.setattr(stepcourse, "record_parts", on_records)
    _run(keys, rehearsal.Rehearsal(keys.hub.config, keys.hub.clock))
    assert records
