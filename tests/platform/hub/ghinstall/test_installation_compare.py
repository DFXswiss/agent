"""The mirror's installations in comparison with the installation's read (ADR-2032 S5a, `agent_hub.ghinstall.observed`
and `.compare`), on a real PostgreSQL where the mirror is read.

A difference counts only once it held through the settling time - in two answers of the read at least
`compare.SETTLE_SECONDS` apart -, so a delivery seconds late never counts; an installation the mirror does not know is
seeded from the read; the two existing readers hand their complete answer over and keep answering exactly as before."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import github_access
from agent_hub.features import GITHUB_MIRROR_REFS, Switches
from agent_hub.ghinstall import compare, figures, jobs
from agent_hub.ghinstall.observed import MAX_KEYS, OBSERVED, Observation, Observed
from tests.platform.hub import installation as hub_installation
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghinstall.support import (
    APP_ID,
    INSTALLATION,
    OTHER_APP_ID,
    Connection,
    deliver,
    held,
    hooks,
    installation,
    installation_repositories,
    installation_row,
    repo,
)
from tests.platform.hub.test_github_access import API

NOW = FIXED_NOW
READ_EVERY = timedelta(seconds=300)


def answer(numbers: list[int], at: datetime, *, app_id: int = APP_ID, capped: bool = False) -> Observation:
    """An answer of the installation's read naming `repo-<n>` of `numbers`."""
    found = tuple(sorted((500 + n, f"invented-org/repo-{n}") for n in numbers))
    return Observation(app_id, INSTALLATION, found, capped, at)


def compared(writer: Connection, seen: Observation) -> str | None:
    with writer.transaction():
        return compare.compare_one(writer, seen, seen.at)


def differences() -> dict[str, int]:
    lines = [line for line in figures.FIGURES.lines() if line.startswith(figures.DIFFERENCES_NAME + "{")]
    return {line.split('"')[1]: int(line.rsplit(" ", 1)[1]) for line in lines}


@pytest.fixture(autouse=True)
def _on(writer: Connection) -> None:
    hooks(writer, NOW)
    OBSERVED.switch(True)
    figures.FIGURES.switch(True)


def test_an_installation_the_mirror_does_not_know_is_seeded_then_compared(writer: Connection) -> None:
    assert compared(writer, answer([1, 2], NOW)) == "seeded"
    row = installation_row(writer)
    assert row is not None and (row["app_id"], row["repos_known"], row["source"], row["seq"]) == (
        APP_ID,
        True,
        "read",
        None,
    )
    assert held(writer) == {501: "invented-org/repo-1", 502: "invented-org/repo-2"}
    assert compared(writer, answer([1, 2], NOW + READ_EVERY)) == "equal"
    assert differences() == {"missing": 0, "extra": 0, "name": 0, "deleted": 0}


def test_a_set_made_unknown_by_a_selection_change_is_seeded_again(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1), repo(2)]))], NOW)
    deliver(writer, [("installation_repositories", installation_repositories("added", selection="all"))], NOW)
    assert compared(writer, answer([1, 3], NOW)) == "seeded"
    assert held(writer) == {501: "invented-org/repo-1", 503: "invented-org/repo-3"}
    row = installation_row(writer)
    # its facts stay the deliveries'
    assert row is not None and (row["repos_known"], row["source"]) == (True, "delivery")


def test_a_difference_counts_once_it_held_through_the_settling_time(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert compared(writer, answer([1, 2], NOW)) == "settling"  # the delivery of repo-2 may be on its way
    assert differences()["missing"] == 0
    assert compared(writer, answer([1, 2], NOW + READ_EVERY)) == "differs"
    assert differences()["missing"] == 1
    assert compared(writer, answer([1, 2], NOW + 2 * READ_EVERY)) == "differs"
    assert differences()["missing"] == 1  # counted once while it holds
    assert 'agent_hub_github_installation_differing{cause="missing"} 1' in figures.FIGURES.lines()
    assert compared(writer, answer([1], NOW + 3 * READ_EVERY)) == "equal"
    assert compared(writer, answer([1, 2], NOW + 4 * READ_EVERY)) == "settling"
    assert compared(writer, answer([1, 2], NOW + 5 * READ_EVERY)) == "differs"
    assert differences()["missing"] == 2  # it resolved and came back


def test_a_delivery_seconds_late_never_counts(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert compared(writer, answer([1, 2], NOW)) == "settling"
    added = installation_repositories("added", [repo(2)], updated_at="2026-11-21T12:00:05Z")
    deliver(writer, [("installation_repositories", added)], NOW + timedelta(seconds=5))
    assert compared(writer, answer([1, 2], NOW + READ_EVERY)) == "equal"
    assert differences() == {"missing": 0, "extra": 0, "name": 0, "deleted": 0}


def test_an_answer_too_soon_after_the_one_before_counts_nothing_new(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1), repo(3)]))], NOW)
    assert compared(writer, answer([1], NOW)) == "settling"  # repo-3 extra
    assert compared(writer, answer([1], NOW + timedelta(seconds=10))) == "settling"
    assert compared(writer, answer([1], NOW + timedelta(seconds=100))) == "settling"
    assert differences()["extra"] == 0
    assert compared(writer, answer([1], NOW + timedelta(seconds=compare.SETTLE_SECONDS))) == "differs"
    assert differences()["extra"] == 1


def test_names_and_a_deleted_installation_differ_by_their_causes(writer: Connection) -> None:
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    renamed = Observation(APP_ID, INSTALLATION, ((501, "invented-org/other-name"),), False, NOW)
    found = compare.items(renamed, held(writer), deleted=True)
    assert found == frozenset({("name", 501), ("deleted", INSTALLATION)})


def test_a_capped_answer_and_another_app_s_installation_are_not_compared(writer: Connection) -> None:
    assert compared(writer, answer([1], NOW, capped=True)) == "capped"
    assert installation_row(writer) is None
    deliver(writer, [("installation", installation("created", [repo(1)]))], NOW)
    assert compared(writer, answer([1], NOW, app_id=OTHER_APP_ID)) == "other_app"


def test_the_store_keeps_the_newest_complete_answer_while_switched_on() -> None:
    store = Observed(clock=lambda: NOW.timestamp())
    store.observe(APP_ID, INSTALLATION, [(501, "Invented-Org/Repo-1")], 1000)
    assert store.take() == []  # off: nothing kept
    store.switch(True)
    store.observe(APP_ID, INSTALLATION, [(501, "Invented-Org/Repo-1"), (None, "x/y"), (502, "not a name")], 1000)
    store.observe(APP_ID, INSTALLATION, [(501, "Invented-Org/Repo-1"), (503, "invented-org/repo-3")], 2)
    (kept,) = store.take()
    assert kept.repositories == ((501, "invented-org/repo-1"), (503, "invented-org/repo-3"))
    assert kept.capped is True and kept.at == datetime.fromtimestamp(NOW.timestamp(), UTC)
    for installation_id in range(MAX_KEYS + 3):
        store.observe(APP_ID, installation_id + 1, [], 1000)
    assert len(store.take()) == MAX_KEYS
    store.observe(APP_ID, INSTALLATION, object(), 1000)  # type: ignore[arg-type]  # never raises
    assert store.failures == 1


def test_the_job_compares_what_the_read_answered_after_the_walk(
    hub_pool: ConnectionPool[Any], writer: Connection
) -> None:
    features = Switches("local", frozenset({GITHUB_MIRROR_REFS}))
    context = SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=features))
    jobs.run_job(context)
    OBSERVED.observe(APP_ID, INSTALLATION, [(501, "invented-org/repo-1")], 1000)
    jobs.run_job(context)
    assert held(writer) == {501: "invented-org/repo-1"}
    lines = figures.FIGURES.lines()
    assert 'agent_hub_github_installation_compared_total{outcome="seeded"} 1' in lines
    assert len([line for line in lines if not line.startswith("#")]) == 25 + 6 + 4 + 4 + 3  # the fixed grid


def test_the_reader_app_s_read_hands_its_answer_over_and_answers_as_before() -> None:
    """`github_access.InstalledRepositories`: the scope's answer is unchanged, and the store gets the same repositories
    with GitHub's IDs, for the App and the installation of the read."""

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            granted = json.loads(request.content)["permissions"]
            body = {"token": "ghs_metadata", "expires_at": "2099-01-01T00:00:00Z", "permissions": granted}
            return httpx.Response(201, json={**body, "repository_selection": "selected"})
        names = [{"id": 501, "full_name": "Synthetic-Org/Alpha"}, {"id": 502, "full_name": "synthetic-org/beta"}]
        return httpx.Response(200, json={"total_count": 2, "repositories": names})

    found = github_access.installation_of(hub_installation.config(github_api_url=API))
    assert found is not None
    source = github_access.InstalledRepositories(found, transport=httpx.MockTransport(github))
    try:
        assert source() == frozenset({"synthetic-org/alpha", "synthetic-org/beta"})
    finally:
        source.close()
    (kept,) = OBSERVED.take()
    credentials = found.credentials
    assert (kept.app_id, kept.installation_id, kept.capped) == (credentials.app_id, credentials.installation_id, False)
    assert kept.repositories == ((501, "synthetic-org/alpha"), (502, "synthetic-org/beta"))
