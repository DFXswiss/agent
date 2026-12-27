"""U-HUB-urgency (ADR-1148 section 6 point 3): the job `urgency.sweep` is registered (every 60 s) and ends the holds of
sessions that ended, one task per short transaction of its own."""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from agent_hub.jobs import Job
from agent_hub.jobs.runner import check_jobs
from agent_hub.models import access
from agent_hub.registry import JOBS, concat_sequences, discover
from agent_hub.sessions.taskstate import lock_task
from agent_hub.urgency import jobs, rule, store
from tests.platform.hub.conftest import HubDatabase, hub_environ, switched_off
from tests.platform.hub.models.support import Keys
from tests.platform.hub.urgency.support import audits, figures_of, holds, recorded, started, subject


@pytest.fixture
def hub_config(migrated_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The billing suites' hub configuration with the feature switches of the test (`switched_off`)."""
    config = load_config(
        hub_environ(
            migrated_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


def test_the_job_is_registered() -> None:
    assert dict(discover(JOBS))["urgency"] == jobs.JOBS
    [job] = [job for job in check_jobs(concat_sequences(JOBS)) if job.name == "urgency.sweep"]
    assert isinstance(job, Job)
    assert (job.interval_seconds, job.initial_delay_seconds, job.run) == (60.0, 0.0, jobs.sweep)


def test_a_pass_ends_the_holds_of_ended_sessions(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    task, session = started(keys)
    recorded(keys, subject(keys, session, task), 1.0)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert jobs.sweep(keys.hub) == 0
    assert "urgency.sweep" not in caplog.text
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert jobs.sweep(keys.hub) == 1
    assert "urgency.sweep ended=1" in caplog.text
    assert holds(keys, session)[0][6] == "ended"


def test_a_pass_stores_the_figures_of_the_organizations_with_an_open_hold(keys: Keys) -> None:
    """ADR-1148 section 7: the pass computes the figures of every variant of every organization with an open hold of
    a live session and stores them, the reads of the task page and "My subscriptions" only read them."""
    task, session = started(keys)
    recorded(keys, subject(keys, session, task), 1.0)
    keys.hub.clock.advance(60)
    assert jobs.sweep(keys.hub) == 0
    assert keys.rows("SELECT variant, computed_at FROM hub.urgency_figure ORDER BY variant") == [
        ("fable", keys.hub.clock()),
        ("general", keys.hub.clock()),
        ("openai", keys.hub.clock()),
    ]
    assert jobs.figures(keys.hub) == 1


def test_a_pass_computes_first_and_holds_no_lock_while_it_computes(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191 section 3: the pass computes every organization's figures before it writes any, so while it computes
    it holds no lock on `hub.urgency_figure` that a reader or the next pass could wait for; it writes all of them in
    one short upsert at the end."""
    first_task, first = started(keys)
    recorded(keys, subject(keys, first, first_task), 1.0)
    other = UUID(str(uuid7()))
    second_task, second = started(keys)
    recorded(keys, subject(keys, second, second_task, org=other), 1.0)
    earlier, last = sorted([UUID(keys.org), other], key=str)
    locks: list[int] = []
    held = (
        "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
        " WHERE c.relname = 'urgency_figure' AND l.mode = 'RowExclusiveLock'"
    )

    def org_figures(
        _connection: object, org: UUID, now: datetime, _platform: object, *, admin: bool = False
    ) -> rule.OrgFigures:
        del admin  # ADR-1907: the switch of an admin's private organization plays no part in this pass
        if org == last:
            # the pass computed the first organization already: nothing of it is written yet
            [(count,)] = keys.rows(held)
            locks.append(int(count))
        return figures_of(now, general=5.0, openai=4.0)

    monkeypatch.setattr(rule, "org_figures", org_figures)
    keys.hub.clock.advance(60)
    assert jobs.figures(keys.hub) == 2
    assert locks == [0]
    assert keys.rows("SELECT org_id, variant, free_percent FROM hub.urgency_figure ORDER BY org_id, variant") == [
        (earlier, "fable", None),
        (earlier, "general", 5.0),
        (earlier, "openai", 4.0),
        (last, "fable", None),
        (last, "general", 5.0),
        (last, "openai", 4.0),
    ]


@switched_off
def test_switched_off_a_pass_computes_no_figure(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Section 7 point 6: with the switch off nothing is computed; the holds of ended sessions still end."""
    task, session = started(keys)
    recorded(keys, subject(keys, session, task), 1.0)
    held = keys.rows("SELECT variant, computed_at FROM hub.urgency_figure")
    keys.hub.clock.advance(60)

    def computed(*_args: object) -> None:
        raise AssertionError("a figure is computed while the switch is off")

    monkeypatch.setattr(store, "live_figures", computed)
    monkeypatch.setattr(store, "keep_figures", computed)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert jobs.sweep(keys.hub) == 1
    assert jobs.figures(keys.hub) == 0
    assert keys.rows("SELECT variant, computed_at FROM hub.urgency_figure") == held


@switched_off
def test_switched_off_a_hold_released_after_the_jobs_read_is_not_ended_twice(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1148 section 9 point 2: with the switch off the job reads the open holds of live sessions without a lock and
    locks each task afterwards. A decision that releases the hold in that gap (cause `figure`, committed) leaves the
    job nothing to end: it counts 0, decides nothing again and writes no second release audit row."""
    task, session = started(keys)
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds())
    released = dataclasses.replace(subject(keys, session, task), now=keys.hub.clock())

    def lock_after_the_release(connection: Any, task_id: Any) -> Any:
        # the decision's own transaction, between the job's read and its lock of the task
        assert recorded(keys, released, 50.0).cause == "figure"
        return lock_task(connection, task_id)

    decided: list[Any] = []

    def deciding(*args: Any, **kwargs: Any) -> list[Any]:
        decided.append((args, kwargs))
        return []

    monkeypatch.setattr(store, "lock_task", lock_after_the_release)
    monkeypatch.setattr(access, "decide_again", deciding)
    assert jobs.sweep(keys.hub) == 0
    assert decided == []
    assert [row[6] for row in holds(keys, session)] == ["figure"]
    assert [action for action, *_rest in audits(keys, session)] == ["session.urgency_held", "session.urgency_released"]
