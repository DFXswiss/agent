"""The walk of the App's installations on a real PostgreSQL (ADR-2032 S5a, `agent_hub.ghinstall.facts` and `.walk`).

The deliveries are written in GitHub's documented shape (webhook-facts.md table G, `support`): the installation's row,
its account and its repositories follow GitHub's word only through an App's own webhook, keep GitHub's order of the
installation object, make the set unknown where GitHub leaves an array empty (cap 19), and a delivery the walk cannot
apply never stops it."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from agent_hub.features import GITHUB_MIRROR_REFS, Switches
from agent_hub.ghinstall import facts, jobs, walk
from agent_hub.ghinstall.figures import FIGURES
from agent_hub.ghinstall.observed import OBSERVED
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghinstall.support import (
    ACCOUNT_ID,
    APP_HOOK,
    APP_ID,
    INSTALLATION,
    OTHER_APP_HOOK,
    OTHER_APP_ID,
    OWNER_HOOK,
    Connection,
    deliver,
    held,
    hooks,
    installation,
    installation_repositories,
    installation_row,
    installation_target,
    owners,
    repo,
    repository,
    stored,
)

NOW = FIXED_NOW


@pytest.fixture(autouse=True)
def _hooks(writer: Connection) -> None:
    hooks(writer, NOW)


def test_an_installation_created_writes_its_row_its_account_and_its_repositories(writer: Connection) -> None:
    assert deliver(writer, [("installation", installation("created", [repo(1), repo(2)]))], NOW) == ["projected"]
    row = installation_row(writer)
    assert row is not None
    assert {key: row[key] for key in ("app_id", "account_id", "account_login", "target_type")} == {
        "app_id": APP_ID,
        "account_id": ACCOUNT_ID,
        "account_login": "invented-org",
        "target_type": "organization",
    }
    assert row["repository_selection"] == "selected"
    assert row["permissions"] == ["checks:read", "metadata:read", "pull_requests:write"]
    assert row["events"] == ["check_run", "pull_request", "push"]
    assert (row["repos_known"], row["unknown_reason"], row["deleted"], row["suspended"]) == (True, None, False, False)
    assert row["source"] == "delivery" and row["seq"] is not None
    assert held(writer) == {501: "invented-org/repo-1", 502: "invented-org/repo-2"}
    assert owners(writer) == [(ACCOUNT_ID, "invented-org", "organization")]


def test_a_created_without_a_list_leaves_the_set_unknown(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created"))], NOW)
    row = installation_row(writer)
    assert row is not None and (row["repos_known"], row["unknown_reason"]) == (False, "listing")
    assert held(writer) == {}


def test_repositories_added_and_removed_follow_the_order_of_arrival(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    outcomes = deliver(
        writer,
        [
            ("installation_repositories", installation_repositories("added", [repo(2), repo(3)])),
            ("installation_repositories", installation_repositories("removed", removed=[repo(1)])),
            ("installation_repositories", installation_repositories("removed", removed=[repo(1)])),
        ],
        NOW,
    )
    assert outcomes == ["projected", "projected", "projected"]
    assert held(writer) == {502: "invented-org/repo-2", 503: "invented-org/repo-3"}
    removed = writer.execute(
        "SELECT removed, source FROM hub.gh_installation_repo WHERE installation_id = %s AND repository_id = 501",
        (INSTALLATION,),
    ).fetchone()
    assert removed == (True, "delivery")  # a removal is a flag; no row is deleted (E-66)


def test_a_change_of_the_selection_makes_the_set_unknown(writer: Connection) -> None:
    """Cap 19 of the plan: when the selection changes GitHub leaves an array empty, so the set is no longer known."""
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    deliver(writer, [("installation_repositories", installation_repositories("added", selection="all"))], NOW)
    row = installation_row(writer)
    assert row is not None
    assert (row["repository_selection"], row["repos_known"], row["unknown_reason"]) == ("all", False, "selection")


def test_only_the_app_s_own_webhook_speaks_for_its_installations(writer: Connection) -> None:
    created = installation("created", [repo(1)])
    assert deliver(writer, [("installation", created)], NOW, hook=OWNER_HOOK) == ["refused"]
    assert deliver(writer, [("installation", created)], NOW, hook=OTHER_APP_HOOK) == ["refused"]  # names APP_ID
    assert installation_row(writer) is None and held(writer) == {} and owners(writer) == []
    deliver(writer, [("installation", created)], NOW)
    forged = installation("created", [repo(9)], app_id=OTHER_APP_ID)  # the other App claims the installation
    assert deliver(writer, [("installation", forged)], NOW, hook=OTHER_APP_HOOK) == ["refused"]
    renamed = installation_target("taken-over")
    assert deliver(writer, [("installation_target", renamed)], NOW, hook=OTHER_APP_HOOK) == ["refused"]
    assert held(writer) == {501: "invented-org/repo-1"}
    row = installation_row(writer)
    assert row is not None and (row["app_id"], row["account_login"]) == (APP_ID, "invented-org")


def test_an_older_installation_fact_changes_nothing_and_deleted_is_final(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)], updated_at="2026-11-21T10:00:00Z"))], NOW)
    newer = installation("suspend", updated_at="2026-11-21T11:00:00Z", suspended_at="2026-11-21T11:00:00Z")
    older = installation("unsuspend", updated_at="2026-11-21T10:30:00Z")
    deliver(writer, [("installation", newer), ("installation", older)], NOW)
    row = installation_row(writer)
    assert row is not None and row["suspended"] is True  # the older fact arrived late and changed nothing
    deliver(writer, [("installation", installation("deleted", updated_at="2026-11-21T12:00:00Z"))], NOW)
    later = installation("unsuspend", updated_at="2026-11-21T13:00:00Z")
    assert deliver(writer, [("installation", later)], NOW) == ["unchanged"]
    added = installation_repositories("added", [repo(2)], updated_at="2026-11-21T13:00:00Z")
    assert deliver(writer, [("installation_repositories", added)], NOW) == ["unchanged"]
    row = installation_row(writer)
    assert row is not None and row["deleted"] is True
    assert held(writer) == {501: "invented-org/repo-1"}


def test_a_unix_time_orders_like_an_iso_time(writer: Connection) -> None:
    """GitHub's schema of the installation object allows both forms of `updated_at`."""
    first = int((NOW - timedelta(hours=1)).timestamp())
    deliver(writer, [("installation", installation("created", [repo(1)], updated_at=first))], NOW)
    row = installation_row(writer)
    assert row is not None and row["as_of"] == NOW - timedelta(hours=1, microseconds=NOW.microsecond)


def test_a_renamed_account_renames_its_owner_and_its_installation(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert deliver(writer, [("installation_target", installation_target("Renamed-Org"))], NOW) == ["projected"]
    assert owners(writer) == [(ACCOUNT_ID, "renamed-org", "organization")]
    row = installation_row(writer)
    assert row is not None and row["account_login"] == "renamed-org"


def test_repository_events_change_only_an_installation_of_every_repository(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert deliver(writer, [("repository", repository("created", 2))], NOW) == ["unchanged"]  # selected: no add
    assert held(writer) == {501: "invented-org/repo-1"}
    deliver(writer, [("installation", installation("new_permissions_accepted", selection="all"))], NOW)
    outcomes = deliver(
        writer,
        [
            ("repository", repository("created", 2)),
            ("repository", repository("renamed", 1, owner="invented-org")),
            ("repository", repository("deleted", 2)),
            ("repository", repository("created", 3, installed=False)),
        ],
        NOW,
    )
    assert outcomes == ["projected", "projected", "projected", "skipped"]
    assert held(writer) == {501: "invented-org/repo-1"}
    renamed = repository("renamed", 1)
    renamed["repository"] = {**renamed["repository"], "full_name": "invented-org/Better-Name"}
    deliver(writer, [("repository", renamed)], NOW)
    assert held(writer) == {501: "invented-org/better-name"}


def test_a_faulty_delivery_fails_alone_and_the_walk_goes_on(writer: Connection) -> None:
    broken = installation("created", [{"id": 1}])  # an entry without a full name
    with writer.transaction():
        stored(writer, "installation", b"not json", NOW, APP_HOOK)
        stored(writer, "installation", broken, NOW, APP_HOOK)
    outcomes = deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert outcomes == ["failed", "failed", "projected"]
    assert held(writer) == {501: "invented-org/repo-1"}


def test_the_walk_reads_only_the_installations_events(writer: Connection) -> None:
    with writer.transaction():
        stored(writer, "pull_request", {"action": "opened"}, NOW, APP_HOOK)
        last = stored(writer, "push", {"ref": "refs/heads/main"}, NOW, APP_HOOK)
    assert deliver(writer, [], NOW) == []
    position = writer.execute("SELECT seq FROM hub.gh_installation_position WHERE id = 1").fetchone()
    assert position == (0,)  # nothing of these events was read, so the position stays
    seq = stored(writer, "installation", installation("created", [repo(1)]), NOW, APP_HOOK)
    assert seq > last
    assert deliver(writer, [], NOW) == ["projected"]
    assert writer.execute("SELECT seq FROM hub.gh_installation_position WHERE id = 1").fetchone() == (seq,)


def test_facts_skip_every_other_event_and_action() -> None:
    assert facts.read("push", {"ref": "x"}).skipped == "push"
    assert facts.read("installation", {"action": "frobbed"}).skipped == "installation.frobbed"
    assert facts.read("repository", {"action": "edited"}).skipped == "repository.edited"
    assert facts.read("repository", repository("created", 1, installed=False)).skipped == "repository.no_installation"
    with pytest.raises(facts.Missing, match="installation.account"):
        facts.read("installation", installation("created", account={"id": ACCOUNT_ID}))


def test_the_job_is_the_walk_and_does_nothing_while_switched_off(
    hub_pool: ConnectionPool[Any], writer: Connection
) -> None:
    assert [(job.name, job.interval_seconds) for job in jobs.JOBS] == [("ghinstall.pass", jobs.PASS_SECONDS)]
    stored(writer, "installation", installation("created", [repo(1)]), NOW, APP_HOOK)
    off = SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=Switches("stg")))
    jobs.run_job(off)
    assert installation_row(writer) is None and FIGURES.lines() == [] and OBSERVED.on is False
    on = Switches("local", frozenset({GITHUB_MIRROR_REFS}))
    jobs.run_job(SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=on)))
    assert held(writer) == {501: "invented-org/repo-1"}
    lines = FIGURES.lines()
    assert 'agent_hub_github_installation_deliveries_total{event="installation",outcome="projected"} 1' in lines
    assert walk.walk_one(writer, NOW) is None  # the pass walked to the newest delivery of these events
