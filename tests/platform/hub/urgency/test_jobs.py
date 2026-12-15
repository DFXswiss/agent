"""U-HUB-urgency (ADR-1148 section 6 point 3): the job `urgency.sweep` is registered (every 60 s) and ends the holds of
sessions that ended in one transaction of its pass."""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime
from uuid import UUID

import pytest

from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from agent_hub.jobs import Job
from agent_hub.jobs.runner import check_jobs
from agent_hub.registry import JOBS, concat_sequences, discover
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import jobs, rule, store
from tests.platform.hub.conftest import HubDatabase, hub_environ, switched_off
from tests.platform.hub.models.support import Keys
from tests.platform.hub.urgency.support import figure_at, holds, recorded, started, subject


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
    """ADR-1148 section 7: the pass computes the figures of both variants of every organization with an open hold of
    a live session and stores them, the reads of the task page and "My subscriptions" only read them."""
    task, session = started(keys)
    recorded(keys, subject(keys, session, task), 1.0)
    keys.hub.clock.advance(60)
    assert jobs.sweep(keys.hub) == 0
    assert keys.rows("SELECT variant, computed_at FROM hub.urgency_figure ORDER BY variant") == [
        ("fable", keys.hub.clock()),
        ("general", keys.hub.clock()),
    ]
    assert jobs.figures(keys.hub) == 1


def test_a_pass_computes_first_and_holds_no_lock_while_it_computes(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191 section 3: the pass computes every organization's figures before it writes any, so a request that
    stores a figure meanwhile - a hold that begins in an organization the pass computed already - does not wait for
    the rest of the pass."""
    first_task, first = started(keys)
    recorded(keys, subject(keys, first, first_task), 1.0)
    other = UUID(str(uuid7()))
    second_task, second = started(keys)
    recorded(keys, subject(keys, second, second_task, org=other), 1.0)
    earlier, last = sorted([UUID(keys.org), other], key=str)
    stored: list[UUID] = []

    def org_figures(_connection: object, org: UUID, now: datetime, _platform: object) -> tuple[OrgFigure, None]:
        if org == last:
            # a request stores the figure of the organization the pass computed before this one, and must not wait
            with keys.hub.pool.connection() as request, request.transaction():
                request.execute("SET LOCAL lock_timeout = '200ms'")
                store.keep_figure(request, earlier, rule.GENERAL, (2.0, now), now)
                stored.append(earlier)
        return figure_at(5.0, now), None

    monkeypatch.setattr(rule, "org_figures", org_figures)
    keys.hub.clock.advance(60)
    assert jobs.figures(keys.hub) == 2
    assert stored == [earlier]
    assert keys.rows("SELECT org_id, variant, free_percent FROM hub.urgency_figure ORDER BY org_id, variant") == [
        (earlier, "fable", None),
        (earlier, "general", 5.0),
        (last, "fable", None),
        (last, "general", 5.0),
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
