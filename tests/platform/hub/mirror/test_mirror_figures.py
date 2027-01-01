"""The ages that show a standstill of the lane jobs (ADR-4716 section 6, `agent_hub.mirror.figures`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg

from agent_hub.config import HubConfig
from agent_hub.github_access import IN_EFFECT
from agent_hub.mirror import duty, figures
from agent_hub.mirror.duty import MIRROR, Duty
from agent_hub.pulls import overview, sync
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, KeyRing
from tests.platform.hub.mirror.support import started, until

ORG = "01a2a000-0000-7000-8000-0000000000e1"
READ = "dfxswiss/read"
NOW = FIXED_NOW


def test_a_repository_the_reader_reads_shows_its_age_and_no_other_does(writer: psycopg.Connection[Any]) -> None:
    """A repository never reconciled counts from its listing; one GitHub refuses, one whose reader is held and one no
    longer listed have alarms of their own, or need none; one the hub reads for the overview alone has no build of merge
    facts the mirror could prove."""
    names = ("Read", "New", "Refused", "Held", "Gone")
    entries = [CoreRepo(f"DFXswiss/{name}", None, ("main",)) for name in names]
    writer.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
        (ORG, ["DFXswiss/Seen"], ORG, NOW - timedelta(seconds=500)),
    )
    with writer.transaction():
        setting = overview.setting(writer, ORG)
        sync.write_list(writer, ORG, entries, {}, NOW - timedelta(seconds=500), overview_names=setting)
    writer.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reconciled_at = %s",
        (NOW - timedelta(seconds=90),),
    )
    writer.execute("UPDATE hub.core_repo SET reconciled_at = NULL WHERE full_name = 'dfxswiss/new'")
    writer.execute("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE full_name = 'dfxswiss/refused'")
    writer.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s"
        " WHERE full_name = 'dfxswiss/held'",
        (NOW + timedelta(seconds=600),),
    )
    writer.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE full_name = 'dfxswiss/gone'", (NOW,))
    # the setting names `seen`, so it is in effect and read: only `r.coordinated` keeps it out
    in_effect = figures.RECONCILED.replace("r.coordinated", IN_EFFECT)
    assert [name for name, _ in writer.execute(in_effect)] == ["dfxswiss/new", READ, "dfxswiss/seen"]
    found = figures.measure(writer, NOW)
    assert found.reconciled == (("dfxswiss/new", 500.0), (READ, 90.0))
    assert (found.report, found.holder) == (0.0, duty.HUB)
    text = figures.lines(found)
    assert f'agent_hub_github_reconciled_age_seconds{{repository="{READ}"}} 90.0' in text
    assert "agent_hub_github_budget_report_age_seconds 0.0" in text
    assert 'agent_hub_mirror_duty{holder="hub"} 1' in text
    assert 'agent_hub_mirror_duty{holder="mirror"} 0' in text


def test_the_oldest_report_no_fold_took_and_the_process_that_runs_the_jobs(
    writer: psycopg.Connection[Any], hub_config: HubConfig, hub_pool: Any, clock: FixedClock
) -> None:
    device = KeyRing(hub_pool, clock).device().principal.principal_id
    for age in (75, 5):
        writer.execute(
            "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) VALUES (%s, %s, '[]')",
            (device, NOW - timedelta(seconds=age)),
        )
    assert figures.measure(writer, NOW).report == 75.0
    mirror = Duty(MIRROR, [], hub_config.database.connect_kwargs())
    with started(mirror):
        until(lambda: mirror.present)
        assert figures.measure(writer, NOW).holder == MIRROR
