"""U-HUB-urgency (ADR-1148 section 6 point 3): the job `urgency.sweep` is registered (every 60 s) and ends the holds of
sessions that ended in one transaction of its pass."""

from __future__ import annotations

import logging

import pytest

from agent_hub.jobs import Job
from agent_hub.jobs.runner import check_jobs
from agent_hub.registry import JOBS, concat_sequences, discover
from agent_hub.urgency import jobs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.urgency.support import holds, recorded, started, subject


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
