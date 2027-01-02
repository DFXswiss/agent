"""ADR-695, addendum of 2027-01-02 (the hub merges in the moment the last merge condition is met): a check result the
hub wrote itself is stored when GitHub accepted it, and the decision on the merge follows at once, without a wait for
the delivery (`agent_hub.pulls.ownresult`); real PostgreSQL, GitHub is a double.

Red before the change: the hub knew the end of its own check only from GitHub's delivery or the reader, and its own
status `agent/migrations` made facts stale that let the head merge."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge.rules.migrations import MIGRATIONS
from agent_hub.cicontrol import jobs, migrations, statuses
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.measuring.writer import NotWritten
from agent_hub.pulls import handoff, ownresult, told
from agent_hub.pulls.queue import DirtyQueue
from tests.platform.hub.cicontrol.support import BACKEND, NUMBER, Scene, github, scene
from tests.platform.hub.merging.support import HEAD

__all__ = ["github", "scene"]

AGGREGATE = "agent/ci"
PASSED = {"checks": "success", "mergeable": True, "migrations": "missing", "migration_files": False}
"""The facts of a head that can be merged and touches no migration."""


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(handoff, "QUEUE", DirtyQueue())
    monkeypatch.setattr(handoff, "THROTTLE", handoff.CheckThrottle())
    told.TOLD.clear()
    yield
    told.TOLD.clear()


def key(scene: Scene) -> tuple[UUID, int]:
    return UUID(scene.repo), NUMBER


def changed(scene: Scene) -> datetime:
    """When the pull request changed last; facts from before that decide nothing."""
    at: datetime = scene.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = %s", NUMBER)[0][0]
    return at


def rows(scene: Scene) -> dict[str, tuple[str, str | None, int]]:
    found = scene.desk.rows("SELECT name, status, conclusion, github_id FROM hub.core_check WHERE head_sha = %s", HEAD)
    return {name: (status, conclusion, ident) for name, status, conclusion, ident in found}


def ci(scene: Scene) -> str:
    return str(scene.desk.rows("SELECT ci FROM hub.core_pull WHERE number = %s", NUMBER)[0][0])


def run(name: str, ident: int, conclusion: str | None, **other: Any) -> dict[str, Any]:
    """GitHub's answer to the write of a check run of the hub's App, in the form of its delivery."""
    app_id, slug = display.app()
    found: dict[str, Any] = {"id": ident, "head_sha": HEAD, "name": name, "conclusion": conclusion}
    found |= {"status": "in_progress" if conclusion is None else "completed", "started_at": "2027-01-02T10:00:00Z"}
    found |= {"completed_at": None if conclusion is None else "2027-01-02T10:05:00Z"}
    found |= {"app": {"id": app_id, "slug": slug}, "check_suite": {"id": 3}}
    return {"check_run": {**found, **other}}


def status(name: str, state: str = "success") -> dict[str, Any]:
    """GitHub's answer to the write of a commit status; it names no commit."""
    at = "2027-01-02T10:05:00Z"
    return {"id": 77, "context": name, "state": state, "created_at": at, "updated_at": at}


def accept(scene: Scene, payload: dict[str, Any], at: datetime, event: str = "check_run", **how: bool) -> int:
    return ownresult.accepted(scene.context.pool, lambda: at, BACKEND, event, payload, **how)


def deliver(scene: Scene, payload: dict[str, Any], at: datetime) -> list[handoff.Read]:
    """GitHub's delivery of the check run reaches the hub."""
    with transaction(scene.context.pool) as connection:
        found = handoff.hand_off(connection, "check_run", {**payload, "repository": {"full_name": BACKEND}}, 5, at)
    return list(found)


def started(scene: Scene, *names: str) -> datetime:
    """The checks run, as their deliveries said; when the last one came."""
    at = changed(scene)
    for ident, name in enumerate(names, 40):
        at += timedelta(seconds=1)
        deliver(scene, run(name, ident, None), at)
    return at


def facts(scene: Scene, found: dict[str, Any], *, failure: str | None = None, behind: int = 0) -> None:
    """The kept facts of the head, built when the pull request had changed last, or `behind` seconds before that."""
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) SELECT repo_id, number, org_id, head_sha, base, %s, true, %s, changed_at,"
        " changed_at - make_interval(secs => %s) FROM hub.core_pull WHERE number = %s",
        Jsonb(found),
        failure,
        behind,
        NUMBER,
    )


def fresh(scene: Scene) -> bool:
    """Whether the kept facts know the newest change, so a decision takes them without a build."""
    found = scene.desk.rows(
        "SELECT f.source_read_at >= p.changed_at FROM hub.core_pull_facts f"
        " JOIN hub.core_pull p ON p.repo_id = f.repo_id AND p.number = f.number"
    )
    return bool(found[0][0])


# -- the end of a check ------------------------------------------------------------------------------------------------


def test_the_end_of_the_hubs_checks_starts_the_decision_without_a_delivery(scene: Scene) -> None:
    """The whole way: the device reports the ends, the hub writes them to GitHub, and with the same pass it holds the
    results and its build is due. No delivery and no reader took part."""
    scene.review()
    scene.turn()
    for order in scene.orders():
        scene.report(order, "running")
        scene.report(order, "ended")
    scene.github.whole = True
    told.TOLD.clear()
    scene.turn()
    assert {name: found[:2] for name, found in rows(scene).items()} == {
        "agent/checks": ("completed", "success"),
        "agent/format": ("completed", "success"),
        AGGREGATE: ("completed", "success"),
    }
    assert rows(scene)[AGGREGATE][2] == scene.github.named()[-1].id  # the one GitHub holds
    assert ci(scene) == "success"
    assert key(scene) in told.TOLD.asked()
    causes = scene.desk.rows("SELECT DISTINCT cause, delivery_seq FROM hub.core_pull_change WHERE kind = 'ci'")
    assert causes == [("read", None)]


def test_a_write_github_did_not_take_is_no_result(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.carry()
    scene.github.whole, scene.github.answer = True, "refused:http_500"
    scene.turn()
    assert rows(scene) == {}
    assert told.TOLD.asked() == {}


def test_the_aggregate_asks_for_its_build_at_once_and_a_single_check_waits_for_it(scene: Scene) -> None:
    """One check beside others that run is announced as its delivery would be; only the aggregate, for which a merge
    waits, is asked for without a wait."""
    at = started(scene, "agent/checks", "agent/format", AGGREGATE)
    told.TOLD.clear()
    assert accept(scene, run("agent/checks", 40, "success"), at + timedelta(seconds=5)) == 1
    assert (ci(scene), told.TOLD.asked()) == ("pending", {})
    assert key(scene) in told.TOLD.known()
    assert changed(scene) == at + timedelta(seconds=5)  # no decision on the facts from before it
    accept(scene, run("agent/format", 41, "success"), at + timedelta(seconds=6))
    accept(scene, run(AGGREGATE, 42, "success"), at + timedelta(seconds=7), decides=True)
    assert ci(scene) == "success"
    assert list(told.TOLD.asked()) == [key(scene)]


def test_a_build_asked_for_later_never_holds_the_end_of_the_aggregate(scene: Scene) -> None:
    at = started(scene, AGGREGATE)
    told.TOLD.clear()
    told.again(key(scene))
    told.TOLD.served(key(scene), told.TOLD.last)
    told.again(key(scene))  # the second ask waits for its time
    assert told.TOLD.due_in(key(scene)) > 0
    assert told.TOLD.known() == {}
    accept(scene, run(AGGREGATE, 40, "success"), at + timedelta(seconds=5), decides=True)
    assert key(scene) in told.TOLD.known()


def test_a_failed_check_is_stored_and_asks_for_no_merge(scene: Scene) -> None:
    at = started(scene, AGGREGATE)
    told.TOLD.clear()
    assert accept(scene, run(AGGREGATE, 40, "failure"), at + timedelta(seconds=5), decides=True) == 1
    assert (ci(scene), told.TOLD.asked()) == ("failure", {})
    assert key(scene) in told.TOLD.known()


def test_the_delivery_that_follows_changes_nothing(scene: Scene) -> None:
    at = started(scene, AGGREGATE)
    accept(scene, run(AGGREGATE, 40, "success"), at + timedelta(seconds=5), decides=True)
    before = changed(scene), rows(scene)
    assert deliver(scene, run(AGGREGATE, 40, "success"), at + timedelta(seconds=9)) == []
    assert (changed(scene), rows(scene)) == before


@pytest.mark.parametrize(
    "payload",
    [
        run(AGGREGATE, 41, None),
        run(AGGREGATE, 41, "cancelled"),
        run(AGGREGATE, 41, "success", app=None, check_suite=None),
        run(AGGREGATE, 41, "success", head_sha="d" * 40),
        run(AGGREGATE, 39, "success"),
        {"check_run": {"id": 41}},
    ],
    ids=["runs", "replaced", "unproven", "other_head", "newer_stands", "id_alone"],
)
def test_what_is_no_newest_result_of_the_head_is_left_to_its_delivery(scene: Scene, payload: dict[str, Any]) -> None:
    at = started(scene, AGGREGATE)
    told.TOLD.clear()
    before = changed(scene), rows(scene)
    assert accept(scene, payload, at + timedelta(seconds=5), decides=True) == 0
    assert (changed(scene), rows(scene), told.TOLD.known()) == (*before, {})


def test_a_status_that_stands_beside_the_check_run_is_known_as_well(scene: Scene) -> None:
    at = changed(scene) + timedelta(seconds=5)
    assert accept(scene, {**status(AGGREGATE), "sha": HEAD}, at, "status", decides=True) == 1
    assert accept(scene, {**status("agent/checks", "error"), "sha": HEAD}, at, "status") == 0
    assert rows(scene) == {AGGREGATE: ("completed", "success", 77)}
    assert key(scene) in told.TOLD.asked()


def test_the_pass_that_keeps_a_standing_status_true_tells_its_result_too(scene: Scene) -> None:
    """A commit status of the aggregate stands on the head from a device's controller, still `pending`."""
    accept(scene, {**status(AGGREGATE), "sha": HEAD}, changed(scene) + timedelta(seconds=1), "status")
    scene.desk.execute("UPDATE hub.core_check SET status = 'pending', conclusion = NULL")
    scene.review()
    scene.turn()
    for order in scene.orders():
        scene.report(order, "running")
        scene.report(order, "ended")
    scene.github.whole = True
    scene.turn()
    found = scene.desk.rows("SELECT conclusion FROM hub.core_check WHERE kind = 'status' AND name = %s", AGGREGATE)
    assert found == [("success",)]


def test_an_error_leaves_the_result_to_the_delivery(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> bool:
        raise RuntimeError("no connection")

    at = started(scene, AGGREGATE)
    monkeypatch.setattr(handoff, "write_check", broken)
    with caplog.at_level(logging.ERROR, logger="agent_hub.pulls"):
        assert accept(scene, run(AGGREGATE, 40, "success"), at + timedelta(seconds=5), decides=True) == 0
    assert "not stored" in caplog.text
    assert rows(scene)[AGGREGATE][0] == "in_progress"


# -- the status of the migrations --------------------------------------------------------------------------------------


@pytest.mark.parametrize("writer", [migrations.Writer(), statuses.ReportWriter()], ids=["migrations", "report"])
def test_the_real_writers_hand_on_githubs_answer_and_nothing_else(writer: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [SimpleNamespace(status=201, data=status(AGGREGATE)), SimpleNamespace(status=422, data={"message": "no"})]
    client = SimpleNamespace(request=lambda *_args, **_kwargs: answers.pop(0))
    monkeypatch.setattr(type(writer), "client", lambda *_args: client)
    head: Any = SimpleNamespace(org="org", repo=BACKEND, sha=HEAD)
    said: tuple[Any, ...] = (head, statuses.Entry(AGGREGATE, "success", "passed"), "https://hub.invented.example")
    if isinstance(writer, migrations.Writer):
        said = ("org", BACKEND, HEAD, migrations.FITS, "https://hub.invented.example")
    assert writer.post(*said) == status(AGGREGATE)
    with pytest.raises(NotWritten, match="status_http_422"):
        writer.post(*said)


class Posts:
    """The writer of `agent/migrations`: GitHub takes the status and shows it."""

    def post(self, _org: str, _repo: str, _sha: str, _text: str, _url: str) -> dict[str, Any]:
        return status(MIGRATIONS)


def test_the_hubs_own_status_keeps_the_facts_of_a_head_that_can_be_merged(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It repeats what the facts say, so the decision goes on with them: no build and no read at GitHub between."""
    monkeypatch.setattr(migrations, "WRITER", [Posts()])
    monkeypatch.setattr(migrations, "_posted", type(migrations._posted)())
    facts(scene, PASSED)
    before = changed(scene)
    assert jobs.write_migrations(scene.context) == 1
    assert rows(scene) == {MIGRATIONS: ("completed", "success", 77)}
    assert (changed(scene), fresh(scene)) == (before, True)
    assert told.TOLD.asked() == {}


@pytest.mark.parametrize(
    ("found", "failure", "behind"),
    [
        ({**PASSED, "checks": "pending"}, None, 0),
        ({**PASSED, "mergeable": False}, None, 0),
        (PASSED, "rate_limited", 0),
        (PASSED, None, 1),
    ],
    ids=["checks_open", "not_mergeable", "failed_build", "already_stale"],
)
def test_facts_the_status_may_change_wait_for_their_build(
    scene: Scene, found: dict[str, Any], failure: str | None, behind: int
) -> None:
    """The checks or GitHub's merge state may have waited for exactly this status, so the build decides."""
    facts(scene, found, failure=failure, behind=behind)
    at = changed(scene) + timedelta(seconds=5)
    assert accept(scene, {**status(MIGRATIONS), "sha": HEAD}, at, "status", known=True) == 1
    assert (changed(scene), fresh(scene)) == (at, False)


def test_a_writer_that_commits_late_is_not_hidden_by_the_status(scene: Scene) -> None:
    """It took its time before the status was stored and commits after it: the facts do not know it."""
    facts(scene, PASSED)
    before = changed(scene)
    accept(scene, {**status(MIGRATIONS), "sha": HEAD}, before + timedelta(seconds=5), "status", known=True)
    assert fresh(scene)
    other = {"id": 15368, "slug": "github-actions"}
    deliver(scene, run("build", 50, "failure", app=other), before + timedelta(seconds=2))
    assert (changed(scene), fresh(scene)) == (before + timedelta(seconds=2), False)
