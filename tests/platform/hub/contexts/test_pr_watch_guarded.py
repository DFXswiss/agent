"""U-HUB-contexts ADR-608 section 7 (one prompt per conflict): a conflict of a core repository the hub itself gave a
prompt of - the guard of open pull requests (ADR-1517) or the conflict job of the coordinator mode (ADR-1417) - counts
as told for the watch (`agent_hub.contexts.watch._guarded`, `_told_by_hub`): the item says so (`guarded`), and a report
keeps it as told by the session that got that prompt. A pull request that mode drives is `guarded` before its job too.

Red on the old state: the guard's notice came first, the device then read the conflict as new and handed its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.openpulls import wakes
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import KEY, NOTICE, answer, item, links, report, state, watched
from tests.platform.hub.contexts.test_pr_watch_pull import (
    HEAD,
    NUMBER,
    REPO,
    CoreOrg,
    bound,
    core_org,
    named,
    tied,
)

pytestmark = without_auto_fix
__all__ = ["core_org"]  # the fixture of the scene

MINUTE = timedelta(minutes=1)


class Scene:
    """The scene's pull request in conflict, which the hub's reader keeps, and its task's resting session."""

    def __init__(self, checkpoints: Checkpoints, core_org: CoreOrg) -> None:
        self.checkpoints, self.desk = checkpoints, checkpoints.outbox.desk
        self.repo, _updated = bound(checkpoints, core_org)
        [(task, session, device)] = self.desk.rows("SELECT task_id::text, id::text, device_id::text FROM hub.session")
        self.task, self.session, self.device = str(task), str(session), str(device)
        state(checkpoints, self.session, "idle")

    def now(self) -> datetime:
        found: datetime = self.checkpoints.outbox.hub.clock()
        return found

    def ordered(self, *, handed: bool = True, at: datetime | None = None, **columns: Any) -> datetime:
        """The guard's notice of the conflict, ordered at `at`, with `columns` changed."""
        ordered_at = at or self.now()
        row = {
            "id": uuid7(),
            "org_id": self.checkpoints.scene.org,
            "repo_id": self.repo,
            "number": NUMBER,
            "head_sha": HEAD,
            "task_id": self.task,
            "kind": "notice",
            "session_id": self.session,
            "ordered_at": ordered_at,
            "next_step": "conflict",
            "delivered_at": ordered_at + MINUTE if handed else None,
            "delivered_by": self.device if handed else None,
            **columns,
        }
        places = ", ".join(["%s"] * len(row))
        self.desk.execute(f"INSERT INTO hub.core_pull_order ({', '.join(row)}) VALUES ({places})", *row.values())
        return ordered_at

    def job(self, *, handed: bool, head: str = HEAD, kind: str = "conflict") -> datetime:
        """The conflict job the coordinator mode gave the task's session."""
        at = self.now()
        self.desk.execute(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
            " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, jsonb_build_object('repo', %s::text, 'number',"
            " %s::int, 'order', jsonb_build_object('id', %s::text, 'kind', %s::text, 'head', %s::text, 'session_id',"
            " %s::text, 'at', %s::text, 'delivered_at', %s::text)))",
            self.task,
            self.checkpoints.scene.writer.id,
            at,
            REPO,
            NUMBER,
            uuid7(),
            kind,
            head,
            self.session if handed else None,
            format_time(at),
            format_time(at) if handed else None,
        )
        return at

    def driving(self, task: str | None = None) -> None:
        """The mode `coordinator` of a task, the scene's own by default, that gave no job yet."""
        self.desk.execute(
            "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
            " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, '{}'::jsonb)",
            task or self.task,
            self.checkpoints.scene.writer.id,
            self.now(),
        )

    def switched_off(self) -> None:
        self.desk.execute("UPDATE hub.task_mode SET state = 'off'")

    def handed_back(self) -> None:
        """The task handed its pull request back to itself (`coordinator.store.handed_back`)."""
        self.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_build_object('others', jsonb_build_object('link:1:x',"
            " jsonb_build_object('repo', %s::text, 'number', %s::int)))",
            REPO,
            NUMBER,
        )

    def guarded(self) -> bool:
        [entry] = watched(self.checkpoints)["items"]
        assert entry.get("guarded", True) is True  # named only where it holds
        return "guarded" in entry

    def report(self, **extra: Any) -> dict[str, Any]:
        """The device reports the conflict, as it does for a guarded item: handed, told by nobody it knows of."""
        status, body = report(self.checkpoints, item(reason="handed", pull=named(), **extra))
        assert status == 200, body
        [found] = body["items"]
        return dict(found)

    def told(self) -> tuple[Any, ...]:
        """What the hub keeps as told of the link: the key, the session and the time."""
        [found] = self.desk.rows("SELECT told_key, told_session_id::text, told_at FROM hub.pr_link_watch")
        return tuple(found)


@pytest.fixture
def scene(checkpoints: Checkpoints, core_org: CoreOrg) -> Scene:
    return Scene(checkpoints, core_org)


def test_a_conflict_the_guard_told_first_gets_no_second_prompt(scene: Scene) -> None:
    """The order of events of the defect: GitHub names the conflict, the guard hands its notice, then the device reads
    the assignment. The item is `guarded`, and the first report stores it as told by the session of that notice at the
    time of its order. From then on it holds without the order: after that was retired, and for any runner."""
    assert not scene.guarded()
    at = scene.ordered()
    assert scene.guarded()
    assert scene.report() == answer("told")
    assert scene.told() == (KEY, scene.session, at)
    assert links(scene.checkpoints)[0]["watch"]["told_at"] == format_time(at)
    assert watched(scene.checkpoints)["items"][0]["told_key"] == KEY
    assert scene.report() == answer()  # the same conflict again: nothing changes
    assert scene.told() == (KEY, scene.session, at)
    scene.desk.execute("UPDATE hub.core_pull_order SET head_sha = %s", "d" * 40)
    [entry] = watched(scene.checkpoints)["items"]
    assert ("guarded" in entry, entry["told_key"], entry["tell"]) == (False, KEY, False)


def test_a_report_of_an_earlier_head_takes_nothing_from_the_prompt_of_the_present_one(scene: Scene) -> None:
    """The device read the conflict on the head before the push, the guard told the one of the present head, and then
    the report arrives: it names its head, so the prompt does not count for the conflict it reports. The report that
    names the present head stores it. Red before: the old conflict was kept as told by the new one's prompt."""
    at = scene.ordered()
    for head, told in (("d" * 40, (None, None, None)), (HEAD, (KEY, scene.session, at))):
        sent = item(reason="handed", pull=named(head_sha=head))
        assert report(scene.checkpoints, sent)[0] == 200
        assert scene.told() == told
    assert scene.desk.rows("SELECT told_head FROM hub.pr_link_watch") == [(HEAD,)]


def test_a_report_takes_a_head_only_where_the_hub_reads_a_repository(scene: Scene) -> None:
    """The assignment says that a report may name the head (`pull_heads`) while it lists a core repository."""
    found = watched(scene.checkpoints)
    assert (found["core_repos"], found["pull_heads"]) == ([REPO], True)
    scene.desk.execute("UPDATE hub.core_repo SET unlisted_at = now()")
    found = watched(scene.checkpoints)
    assert (found["core_repos"], "pull_heads" in found) == ([], False)


def test_a_notice_nobody_took_yet_holds_the_watch_back_for_the_interval(scene: Scene) -> None:
    """It is still to come, so the device hands nothing beside it; but nobody was told, so nothing is stored as told.
    After `REPEAT_AFTER` without a device that takes it the watch tells the conflict itself."""
    scene.ordered(handed=False)
    assert scene.guarded()
    assert scene.report() == answer()
    assert scene.told() == (None, None, None)
    scene.checkpoints.outbox.hub.clock.advance(int(wakes.REPEAT_AFTER.total_seconds()))
    assert not scene.guarded()


def test_a_notice_of_an_ended_session_holds_nothing_back(scene: Scene) -> None:
    """A session that ended takes no notice any more; what it was handed before still counts."""
    scene.ordered(handed=False)
    state(scene.checkpoints, scene.session, "failed")
    assert not scene.guarded()
    scene.desk.execute("UPDATE hub.core_pull_order SET delivered_at = ordered_at, delivered_by = %s", scene.device)
    assert scene.guarded()


@pytest.mark.parametrize(
    "columns",
    [
        {"head_sha": "d" * 40},
        {"next_step": "checks_red"},
        {"task_id": "01930033-0000-7000-8000-0000000000aa"},
        {"session_id": "01930033-0000-7000-8000-0000000000ab"},
    ],
    ids=["another head", "another step", "another task", "another session, not handed"],
)
def test_only_an_order_of_this_conflict_and_this_task_counts(scene: Scene, columns: dict[str, Any]) -> None:
    scene.ordered(handed=False, **columns)
    assert not scene.guarded()


def test_a_notice_the_guard_took_back_counts_for_nothing(scene: Scene) -> None:
    scene.ordered(handed=False)
    scene.desk.execute(
        "UPDATE hub.core_pull_order SET retired_at = ordered_at, retired_session = session_id, session_id = NULL"
    )
    assert not scene.guarded()


def test_a_start_of_the_guard_counts_as_its_notice(scene: Scene) -> None:
    at = scene.ordered(kind="start")
    assert scene.guarded()
    scene.report()
    assert scene.told() == (KEY, scene.session, at)


def test_a_conflict_that_returned_after_a_clean_read_is_told_again(scene: Scene) -> None:
    """The prompt of before the clean read was the one of an ended conflict, also on the same head."""
    scene.ordered()
    scene.report()
    assert report(scene.checkpoints, item("clean", key=None, pull=named()))[0] == 200
    assert scene.told() == (None, None, None)
    assert not scene.guarded()
    assert scene.report() == answer()
    assert scene.told() == (None, None, None)
    at = scene.ordered()  # the guard tells the returned one
    assert scene.guarded()
    scene.report()
    assert scene.told() == (KEY, scene.session, at)


@pytest.mark.parametrize("handed", [True, False])
def test_a_clean_report_older_than_the_order_does_not_void_it(scene: Scene, *, handed: bool) -> None:
    """The device read its assignment before the guard ordered and reports `clean` after it: that read counts from the
    report before it, so the order stays the prompt of the conflict and the watch tells no second one. The next clean
    read, of a round after the order, ends it."""
    assert report(scene.checkpoints, item("clean", key=None, pull=named()))[0] == 200
    scene.checkpoints.outbox.hub.clock.advance(60)
    at = scene.ordered(handed=handed)
    assert report(scene.checkpoints, item("clean", key=None, pull=named()))[0] == 200
    assert scene.guarded()
    assert scene.report() == (answer("told") if handed else answer())
    assert scene.told() == ((KEY, scene.session, at) if handed else (None, None, None))
    assert report(scene.checkpoints, item("clean", key=None, pull=named()))[0] == 200
    assert not scene.guarded()


def test_a_first_report_that_reads_clean_voids_no_order(scene: Scene) -> None:
    """Without a report before it nothing says from when the clean read counts: the order stays."""
    scene.desk.execute("DELETE FROM hub.pr_link_watch")  # the one report of the scene
    scene.ordered()
    assert report(scene.checkpoints, item("clean", key=None, pull=named()))[0] == 200
    assert scene.guarded()


def test_a_session_the_watch_told_first_keeps_its_time(scene: Scene) -> None:
    status, _body = report(scene.checkpoints, item(pull=named(), told_session_id=scene.session))
    assert status == 200
    kept = scene.told()
    scene.ordered()
    assert scene.report() == answer()
    assert scene.told() == kept


def test_a_device_that_reports_its_own_notice_beside_the_guards_keeps_nothing(scene: Scene) -> None:
    """A runner that does not know `guarded` seals its notice: the hub keeps none, since the conflict is told."""
    scene.ordered()
    assert scene.report(notice=NOTICE) == answer("told")
    assert scene.desk.rows("SELECT count(*) FROM hub.pr_link_notice") == [(0,)]


@pytest.mark.parametrize("handed", [True, False])
def test_the_conflict_job_of_the_coordinator_counts_too(scene: Scene, *, handed: bool) -> None:
    """It holds by itself once the mode is off: a handed one for good, one that waits for its session for an hour."""
    at = scene.job(handed=handed)
    assert scene.guarded()
    scene.report()
    assert scene.told() == ((KEY, scene.session, at) if handed else (None, None, None))
    scene.switched_off()
    assert scene.guarded()
    scene.checkpoints.outbox.hub.clock.advance(int(wakes.REPEAT_AFTER.total_seconds()))
    assert scene.guarded() is handed


@pytest.mark.parametrize("job", [{"head": "d" * 40}, {"kind": "checks"}], ids=["another head", "another job"])
def test_another_job_of_the_coordinator_is_no_prompt_of_the_conflict(scene: Scene, job: dict[str, str]) -> None:
    scene.job(handed=True, **job)
    scene.switched_off()
    assert not scene.guarded()


@pytest.mark.parametrize("ends", ["switched_off", "handed_back"])
def test_a_pull_request_the_mode_drives_gets_no_notice_of_the_watch(scene: Scene, ends: str) -> None:
    """The mode gives its job `conflict` in any case, so the watch hands nothing, also before that job and long after
    the conflict began; nobody was told yet, so nothing is stored as told. Red before: the watch told the conflict, and
    the job told it again. Once the mode no longer drives the pull request the watch tells it."""
    assert not scene.guarded()
    scene.driving()
    for _ in range(3):
        assert scene.guarded()
        assert scene.report() == answer()
        assert scene.told() == (None, None, None)
        scene.checkpoints.outbox.hub.clock.advance(int(wakes.REPEAT_AFTER.total_seconds()))
    getattr(scene, ends)()
    assert not scene.guarded()


def test_a_pull_request_another_task_drives_gets_no_notice_of_the_watch(scene: Scene) -> None:
    other, _session = scene.checkpoints.outbox.session()
    scene.driving(other)
    assert not scene.guarded()  # the mode of a task without a link to the pull request
    tied(scene.checkpoints, scene.repo, other)
    assert scene.guarded()
    assert scene.report() == answer()
    assert scene.told() == (None, None, None)


def test_nothing_is_read_for_no_conflict(scene: Scene) -> None:
    with scene.checkpoints.outbox.hub.pool.connection() as connection:
        assert hub_watch._guarded(connection, [], scene.now()) == {}
