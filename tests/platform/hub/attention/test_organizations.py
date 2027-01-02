"""U-HUB-attention (the other organizations, KONZEPT E-101, migration `20270102011540_attention_org_total`): what
`GET /v1/me/attention/organizations` answers is what the summary of each organization counts, which change marks whose
numbers, that the job counts them and tells the persons, that no count hides a later change
(`agent_hub.attention.organizations`), and that a commit reaches the open page within a second (CONTRIBUTING E-105),
also when the process that counted it ends with its commit. The starts of a day are stored and counted in the same way
(migration `20270102100020_attention_org_done`), with marks the hub code before it does not remove.

Red on the old state: the hub knew no such route and no such table; then it counted the closed tasks while it answered,
knew no order by the number, and sent the frame only after the commit of the count."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any

import psycopg
import pytest

from agent_hub.attention import organizations
from agent_hub.attention.derive import SITUATIONS
from agent_hub.attention.jobs import JOBS
from agent_hub.crypto.encoding import format_time
from agent_hub.events import paging
from agent_hub.jobs import runner as job_runner
from agent_hub.jobs import wakes
from agent_hub.stream.bus import JOB_CHANNEL, STREAM_CHANNEL, decode
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_across import NOT_CONTRACT, _scene
from tests.platform.hub.conftest import HubDatabase, contracts_registry
from tests.platform.hub.orgs.support import Actor, new_id

STEM = "20270102011540_attention_org_total"
PATH = "/v1/me/attention/organizations"
DONE_DUE = "attention_org_done_due"
KEPT = "SELECT person_id, of, org_id, tasks, others FROM hub.attention_org_total ORDER BY 1, 2, 3"
FIELD = {**{name: f"open_{name}" for name in SITUATIONS}, "open": "open_total", "done": "closed_since"}


def settle(situation: Situation) -> Any:
    """One pass of the job `attention.organizations`."""
    [job] = [item for item in JOBS if item.name == organizations.JOB]
    return job.run(situation.hub.app.state.hub)


def ask(actor: Actor, of: str, without: str, **query: Any) -> dict[str, Any]:
    response = actor.browser.get(PATH, params={"of": of, "without": without, **query})
    assert response.status_code == 200, response.text
    return dict(response.json())


def numbers(actor: Actor, of: str, without: str) -> tuple[list[tuple[str, int]], int | None]:
    """The organizations of the first page with their tasks, and the total."""
    answer = ask(actor, of, without)
    return [(row["org_id"], row["tasks"]) for row in answer["rows"]], answer["total"]


def finished(situation: Situation, actor: Actor, without: str) -> tuple[list[tuple[str, int]], int | None]:
    """The numbers of "Finished today", whose start of the day the job counted."""
    numbers(actor, "done", without)
    settle(situation)
    return numbers(actor, "done", without)


def starts(situation: Situation, actor: Actor) -> list[tuple[datetime, bool]]:
    """The starts of a day stored for a person, and whether each is counted."""
    query = "SELECT since, counted FROM hub.attention_org_day WHERE person_id = %s ORDER BY since"
    return [(since, counted) for since, counted in situation.desk.rows(query, actor.id)]


Mark = tuple[str | None, str | None, str | None]


def marks(situation: Situation, queue: str = "attention_org_due") -> set[Mark]:
    rows = situation.desk.rows(f"SELECT person_id::text, org_id::text, closed_wg::text FROM hub.{queue}")
    return {(person, org, closed_wg) for person, org, closed_wg in rows}


def of_done(found: set[Mark]) -> set[Mark]:
    """The marks that move a closed task or a right, so "Finished today" too."""
    return {(person, org, closed_wg) for person, org, closed_wg in found if org is None or closed_wg is not None}


def old_step(situation: Situation) -> None:
    """What the job of the hub code before migration `20270102100020_attention_org_done` does beside this one during a
    rollout: it removes the marks it counted and counts no start of a day."""
    assert marks(situation)
    situation.desk.execute("DELETE FROM hub.attention_org_due")


def migrate(situation: Situation, owner: psycopg.Connection[Any], stem: str) -> None:
    [(role,)] = situation.desk.rows("SELECT current_user")
    text = files("agent_hub.db").joinpath("migrations", f"{stem}.sql").read_text(encoding="utf-8")
    with owner.transaction():
        owner.execute(text.replace("{writer}", f'"{role}"'))


@pytest.fixture
def newer(situation: Situation) -> str:
    """The scene of the shared fixture with its numbers counted; the newer organization of the writer."""
    org = _scene(situation)
    settle(situation)
    return org


class Heard:
    """The persons who got the frame `attention_orgs` on the bus every hub process hears."""

    def __init__(self, listener: psycopg.Connection[Any]) -> None:
        self.listener = listener
        listener.execute(f"LISTEN {STREAM_CHANNEL}")

    def persons(self, timeout: float = 0.2) -> set[str]:
        items = [decode(found.payload).item for found in self.listener.notifies(timeout=timeout) if found.payload]
        found = [item for item in items if item.frame == organizations.FRAME]
        for item in found:
            assert item.audience.kind == "user"
            contracts_registry().validate("ws/sse/attention_orgs.json", dict(item.data))
        return {str(item.audience.id) for item in found}


@pytest.fixture
def heard(newer: str, migrated_db: HubDatabase) -> Iterator[Heard]:
    assert newer
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        yield Heard(listener)


def test_the_numbers_are_those_of_the_summary_of_each_organization(situation: Situation, newer: str) -> None:
    writer, desk = situation.scene.writer, situation.desk.org
    orgs = writer.browser.get("/v1/me/attention/summary").json()["orgs"]
    assert [entry["org_id"] for entry in orgs] == [newer, desk]
    finished(situation, writer, desk)
    for of, field in FIELD.items():
        for left_out in (newer, desk):
            others = [(entry["org_id"], entry["summary"][field]) for entry in orgs if entry["org_id"] != left_out]
            expected = [entry for entry in others if entry[1] > 0]
            assert (of, *numbers(writer, of, left_out)) == (of, expected, len(expected))
    assert numbers(writer, "answer", desk) == ([(newer, 2)], 1)
    assert numbers(writer, "done", desk) == ([(newer, 1)], 1)


def test_no_number_stands_before_the_count_and_none_for_a_foreign_organization(situation: Situation) -> None:
    newer, writer = _scene(situation), situation.scene.writer
    assert numbers(writer, "answer", situation.desk.org) == ([], None)
    settle(situation)
    assert numbers(writer, "answer", situation.desk.org) == ([(newer, 2)], 1)
    # an organization the caller is no member of leaves nothing out, and no number of others is stored for it
    assert numbers(writer, "answer", new_id()) == ([(newer, 2)], None)
    stranger = situation.scene.world.user()
    assert numbers(stranger, "answer", newer) == ([], None)
    assert finished(situation, stranger, newer) == ([], None)


def _another_org(situation: Situation) -> tuple[str, str]:
    """A further organization of the writer, as the one of the desk, and its workgroup: a person founds only one."""
    org, wg, desk = new_id(), new_id(), situation.desk
    desk.execute(
        "INSERT INTO hub.org SELECT (jsonb_populate_record(NULL::hub.org, to_jsonb(o)"
        " || jsonb_build_object('id', %s::text, 'default_wg', %s::text, 'created_at', %s::timestamptz))).*"
        " FROM hub.org o WHERE o.id = %s",
        *(org, wg, situation.hub.clock(), desk.org),
    )
    desk.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 1)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', %s, 1)"
    desk.execute(member, org, situation.scene.writer.id, "member")
    access = "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 1)"
    desk.execute(access, wg, situation.scene.writer.id)
    return org, wg


@pytest.mark.parametrize("sort", organizations.SORTS)
@pytest.mark.parametrize(
    ("of", "kind"), [("answer", ("needs_decision", "question")), ("done", ("done", "closed"))], ids=["answer", "done"]
)
def test_the_pages_hold_every_organization_once_in_the_order_asked_for(
    situation: Situation, of: str, kind: tuple[str, str], sort: str
) -> None:
    writer, desk = situation.scene.writer, situation.desk.org
    for count in range(12):
        situation.hub.clock.advance(1)
        org, wg = _another_org(situation)
        for _ in range(1 + count % 3):
            task = situation.insert_task(wg, writer.id, org=org)
            situation.insert_record(task, wg, writer.id, kind, situation.hub.clock(), org=org)
    settle(situation)
    finished(situation, writer, desk)
    orgs = writer.browser.get("/v1/me/attention/summary").json()["orgs"]
    expected = [(entry["org_id"], entry["summary"][FIELD[of]]) for entry in orgs if entry["org_id"] != desk]
    if sort == organizations.MOST:
        expected.sort(key=lambda entry: -entry[1])  # of equal numbers the newest organization first, as before
    first = ask(writer, of, desk, sort=sort)
    assert (len(first["rows"]), first["total"]) == (organizations.PAGE_MAX, 12)
    seen: list[tuple[str, int]] = []
    before: dict[str, str] = {}
    for size in (5, 5, 2):
        page = ask(writer, of, desk, sort=sort, limit=5, **before)
        assert (len(page["rows"]), page["total"]) == (size, 12)
        seen += [(row["org_id"], row["tasks"]) for row in page["rows"]]
        before = {"before": page["next_before"]} if page["next_before"] else {}
    assert (seen, before) == (expected, {})


def test_finished_today_begins_at_the_time_of_the_request(situation: Situation, newer: str) -> None:
    writer, desk, now = situation.scene.writer, situation.desk.org, situation.hub.clock()
    late, early = format_time(now), format_time(now - timedelta(minutes=6))
    nothing: dict[str, Any] = {"rows": [], "total": None, "next_before": None}
    assert [ask(writer, "done", desk, since=since) for since in (late, early)] == [nothing, nothing]
    settle(situation)
    assert ask(writer, "done", desk, since=late) == {**nothing, "total": 0}
    page = ask(writer, "done", desk, since=early, limit=1)
    assert page == {"rows": [{"org_id": newer, "tasks": 1}], "total": 1, "next_before": None}


def test_a_new_start_of_a_day_wakes_the_job_which_counts_it_and_tells_the_person(
    situation: Situation, newer: str, heard: Heard, migrated_db: HubDatabase
) -> None:
    writer, reader, desk = situation.scene.writer, situation.scene.reader, situation.desk.org
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {JOB_CHANNEL}")
        assert numbers(writer, "done", desk) == ([], None)
        assert organizations.JOB in [item.payload for item in listener.notifies(timeout=0.2)]
        assert numbers(writer, "done", desk) == ([], None)  # no request counts, also the second one
        assert [counted for _since, counted in starts(situation, writer)] == [False]
        numbers(reader, "done", desk)
        assert settle(situation) == 2
        # also the person without a closed task: their page waits for the number
        assert heard.persons() == {str(writer.id), str(reader.id)}
        assert (numbers(writer, "done", desk), numbers(reader, "done", desk)) == (([(newer, 1)], 1), ([], 0))
        list(listener.notifies(timeout=0.05))
        numbers(writer, "done", desk)
        assert organizations.JOB not in [item.payload for item in listener.notifies(timeout=0.2)]
    assert (settle(situation), heard.persons()) == (0, set())


def test_the_starts_of_a_day_that_are_over_or_too_many_go_with_their_numbers(
    situation: Situation, newer: str, owner: psycopg.Connection[Any]
) -> None:
    writer, desk, now = situation.scene.writer, situation.desk.org, situation.hub.clock()
    days = [now - timedelta(hours=hour) for hour in range(organizations.DAYS_KEPT + 2, 0, -1)]
    for since in days:
        ask(writer, "done", desk, since=format_time(since))
    settle(situation)
    # the ones named last stay, each counted
    assert starts(situation, writer) == [(since, True) for since in days[2:]]
    kept = "SELECT DISTINCT since FROM hub.attention_org_done WHERE person_id = %s ORDER BY since"
    assert situation.desk.rows(kept, writer.id) == [(since,) for since in days[2:]]
    # one named again begins anew
    assert ask(writer, "done", desk, since=format_time(days[0]))["total"] is None
    settle(situation)
    assert ask(writer, "done", desk, since=format_time(days[0]))["rows"] == [{"org_id": newer, "tasks": 1}]
    # a count over everybody holds the starts too
    situation.desk.execute("DELETE FROM hub.attention_org_done")
    owner.execute("INSERT INTO hub.attention_org_due DEFAULT VALUES")
    settle(situation)
    assert ask(writer, "done", desk, since=format_time(days[0]))["rows"] == [{"org_id": newer, "tasks": 1}]
    situation.hub.clock.advance(organizations.DONE_MAX.total_seconds())
    settle(situation)
    assert (starts(situation, writer), situation.desk.rows(kept, writer.id)) == ([], [])


def _cursor(key: str) -> str:
    """A cursor whose key names an organization."""
    return paging.encode_cursor(datetime(2026, 1, 1, tzinfo=UTC), key.format(new_id()))


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"of": None}, "/of"),
        ({"of": "closed"}, "/of"),
        ({"without": None}, "/without"),
        ({"without": "x"}, "/without"),
        ({"limit": "0"}, "/limit"),
        ({"limit": "11"}, "/limit"),
        ({"before": "x"}, "/before"),
        ({"since": "today", "of": "done"}, "/since"),
        ({"since": "2099-01-01T00:00:00.000Z"}, "/since"),
        ({"since": "2000-01-01T00:00:00.000Z", "of": "done"}, "/since"),
        ({"since": "2099-01-01T00:00:00.000Z", "of": "done"}, "/since"),
        ({"sort": "name"}, "/sort"),
        # a cursor belongs to its order
        ({"before": _cursor("3.{}"), "sort": "newest"}, "/before"),
        ({"before": _cursor("{}"), "sort": "tasks"}, "/before"),
        ({"before": _cursor("03.{}"), "sort": "tasks"}, "/before"),
        ({"before": _cursor(f"{2**31}.{{}}"), "sort": "tasks"}, "/before"),
    ],
)
def test_a_malformed_request_is_refused(situation: Situation, query: dict[str, str | None], pointer: str) -> None:
    asked = {"of": "answer", "without": str(situation.desk.org), **query}
    params = {name: value for name, value in asked.items() if value is not None}
    response = situation.scene.reader.browser.get(PATH, params=params, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json().get("detail")) == (400, {"pointers": [pointer]})


def test_a_start_of_the_day_lies_at_most_an_hour_ahead(situation: Situation) -> None:
    """A browser whose clock is ahead names its midnight before the hub's clock reaches it."""
    writer, latest = situation.scene.writer, situation.hub.clock() + organizations.DONE_AHEAD
    assert ask(writer, "done", situation.desk.org, since=format_time(latest))["total"] is None
    later = {"of": "done", "without": situation.desk.org, "since": format_time(latest + timedelta(milliseconds=1))}
    response = writer.browser.get(PATH, params=later)
    assert (response.status_code, response.json().get("detail")) == (400, {"pointers": ["/since"]})
    assert len(starts(situation, writer)) == 1


PERSON, ORG, CLOSED = ("writer", None, None), (None, "org", None), (None, "org", "wg")
QUESTION = " WHERE org_id = %(org)s AND reason = 'question'"
CLOSED_TASK = " WHERE org_id = %(org)s AND reason = 'closed'"


@pytest.mark.parametrize(
    ("statement", "expected", "wakes_with_commit", "after"),
    [
        # a membership and an access
        ("UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %(org)s", {PERSON}, True, ([], 0)),
        ("DELETE FROM hub.org_member WHERE org_id = %(org)s", {PERSON}, True, ([], 0)),
        ("UPDATE hub.org_member SET role = 'member' WHERE org_id = %(org)s", set(), False, ([2], 1)),
        ("UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %(wg)s", {PERSON}, True, ([], 0)),
        ("DELETE FROM hub.wg_access WHERE wg_id = %(wg)s", {PERSON}, True, ([], 0)),
        ("UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %(wg)s", set(), False, ([2], 1)),
        # a record: written often, so its commit notifies nothing (`store.MOVED`)
        ("UPDATE hub.task_attention SET category = 'working', reason = 'working'" + QUESTION, {ORG}, False, ([], 0)),
        ("UPDATE hub.task_attention SET category = 'done', reason = 'closed'" + QUESTION, {CLOSED}, False, ([], 0)),
        ("UPDATE hub.task_attention SET since = now(), seq = seq + 1" + QUESTION, set(), False, ([2], 1)),
        ("UPDATE hub.task_attention SET since = now()" + CLOSED_TASK, {CLOSED}, True, ([2], 1)),
        ("UPDATE hub.task_attention SET since = since, seq = seq + 1" + CLOSED_TASK, set(), False, ([2], 1)),
        ("DELETE FROM hub.task_attention" + QUESTION, {ORG}, True, ([], 0)),
    ],
)
def test_a_change_marks_whom_it_moves_and_the_job_counts_it(
    situation: Situation,
    newer: str,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    *,
    statement: str,
    expected: set[Mark],
    wakes_with_commit: bool,
    after: tuple[list[int], int],
) -> None:
    desk, writer = situation.desk, situation.scene.writer
    [(wg,)] = desk.rows("SELECT default_wg FROM hub.org WHERE id = %s", newer)
    ids = {"writer": str(writer.id), "org": newer, "wg": str(wg)}
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {JOB_CHANNEL}")
        with situation.hub.pool.connection() as connection, connection.transaction():
            connection.execute(statement, {"org": newer, "wg": wg})
            assert list(listener.notifies(timeout=0.05)) == []  # not before the commit
        # other jobs have triggers on these tables too
        woken = [item.payload for item in listener.notifies(timeout=0.2) if item.payload == organizations.JOB]
    assert woken == ([organizations.JOB] if wakes_with_commit else [])
    left = {(ids.get(person or ""), ids.get(org or ""), ids.get(closed or "")) for person, org, closed in expected}
    assert (marks(situation), marks(situation, DONE_DUE)) == (left, of_done(left))
    settle(situation)
    assert (marks(situation), marks(situation, DONE_DUE)) == (set(), set())
    found, total = numbers(writer, "answer", desk.org)
    assert ([tasks for _org, tasks in found], total) == after
    # what the job stored is what a count over everybody finds
    kept = desk.rows(KEPT)
    desk.execute("DELETE FROM hub.attention_org_total")
    owner.execute("INSERT INTO hub.attention_org_due DEFAULT VALUES")
    settle(situation)
    assert desk.rows(KEPT) == kept


def test_an_organization_the_person_left_is_gone_at_once(situation: Situation, newer: str) -> None:
    writer, desk = situation.scene.writer, str(situation.desk.org)
    assert finished(situation, writer, desk) == ([(newer, 1)], 1)
    situation.desk.execute("UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %s", newer)
    for of in ("answer", "done"):
        assert ask(writer, of, desk)["rows"] == []
    settle(situation)
    assert situation.desk.rows("SELECT 1 FROM hub.attention_org_done WHERE org_id = %s", newer) == []
    assert numbers(writer, "done", desk) == ([], 0)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %(wg)s",
        "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %(org)s",
    ],
)
def test_no_stored_number_is_answered_from_a_change_of_rights_until_its_count(
    situation: Situation, newer: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Before the count that follows, and after one that began before the change and stored its numbers after it."""
    desk, writer = situation.desk, situation.scene.writer
    [(wg,)] = desk.rows("SELECT default_wg FROM hub.org WHERE id = %s", newer)
    restore = "UPDATE hub.wg_access SET revoked_seq = NULL", "UPDATE hub.org_member SET removed_seq = NULL"
    counted = organizations._numbers
    assert finished(situation, writer, desk.org) == ([(newer, 1)], 1)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        other.execute(change, {"wg": wg, "org": newer})
        assert [numbers(writer, of, desk.org) for of in ("answer", "done")] == [([], None)] * 2
        settle(situation)
        assert [numbers(writer, of, desk.org) for of in ("answer", "done")] == [([], 0)] * 2
        for statement in restore:
            other.execute(statement)
        settle(situation)
        assert numbers(writer, "answer", desk.org) == ([(newer, 2)], 1)
        assert numbers(writer, "done", desk.org) == ([(newer, 1)], 1)

        def late(*read: Any) -> Any:
            """The rights change after the count read them and before it stores its numbers."""
            other.execute(change, {"wg": wg, "org": newer})
            return counted(*read)

        task = situation.insert_task(wg, writer.id, org=newer)
        situation.insert_record(task, wg, writer.id, ("needs_decision", "question"), situation.hub.clock(), org=newer)
        with monkeypatch.context() as during:
            during.setattr(organizations, "_numbers", late)
            settle(situation)
        stored = "SELECT tasks FROM hub.attention_org_total WHERE person_id = %s AND org_id = %s AND of = 'answer'"
        assert desk.rows(stored, writer.id, newer) == [(3,)]
        assert numbers(writer, "answer", desk.org) == ([], None)
        settle(situation)
        assert numbers(writer, "answer", desk.org) == ([], 0)


def test_marks_the_hub_code_before_removed_still_count_for_finished_today(
    situation: Situation, newer: str, heard: Heard
) -> None:
    """Red while both numbers had one queue: that code's step took the mark away, and the person kept reading the number
    of the tasks they may no longer read."""
    desk, writer = situation.desk, situation.scene.writer
    [(wg,)] = desk.rows("SELECT default_wg FROM hub.org WHERE id = %s", newer)
    assert finished(situation, writer, desk.org) == ([(newer, 1)], 1)
    heard.persons()
    close = "UPDATE hub.task_attention SET category = 'done', reason = 'closed', since = %s"
    desk.execute(close + " WHERE org_id = %s AND reason = 'question'", situation.hub.clock(), newer)
    old_step(situation)
    assert settle(situation) == 2  # one mark per task, of this queue alone
    assert (heard.persons(), numbers(writer, "done", desk.org)) == ({str(writer.id)}, ([(newer, 3)], 1))
    desk.execute("UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s", wg)
    old_step(situation)
    assert numbers(writer, "done", desk.org) == ([], None)
    assert settle(situation) == 1
    assert (heard.persons(), numbers(writer, "done", desk.org)) == ({str(writer.id)}, ([], 0))


def test_each_number_waits_for_the_marks_of_its_own_queue(situation: Situation, newer: str) -> None:
    desk, writer = situation.desk, situation.scene.writer
    finished(situation, writer, desk.org)
    desk.execute("UPDATE hub.wg_access SET revoked_seq = 99 WHERE user_id = %s", writer.id)
    desk.execute(f"DELETE FROM hub.{DONE_DUE}")
    assert numbers(writer, "answer", desk.org) == ([], None)
    assert numbers(writer, "done", desk.org) == ([(newer, 1)], 1)


def test_a_closed_task_whose_beginning_alone_changes_wakes_the_job_which_counts_it_and_tells_the_person(
    situation: Situation, newer: str, heard: Heard, migrated_db: HubDatabase
) -> None:
    """Out of the stored start of the day and back. Red while the change only left its mark: nobody woke the job."""
    desk, writer = situation.desk, situation.scene.writer
    assert finished(situation, writer, desk.org) == ([(newer, 1)], 1)
    heard.persons()
    stored = "SELECT org_id::text, tasks, others FROM hub.attention_org_done WHERE person_id = %s"
    moved = "UPDATE hub.task_attention SET since = since + %s WHERE org_id = %s AND reason = 'closed'"
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {JOB_CHANNEL}")
        for days, tasks in ((-3, 0), (3, 1)):
            desk.execute(moved, timedelta(days=days), newer)
            woken = [item.payload for item in listener.notifies(timeout=0.2)]
            assert organizations.JOB in woken
            settle(situation)
            assert set(desk.rows(stored, writer.id)) == {(newer, tasks, 0), (str(desk.org), 0, tasks)}
            assert heard.persons() == {str(writer.id)}
            assert numbers(writer, "done", desk.org) == ([(newer, 1)] if tasks else [], tasks)


def test_a_stored_record_wakes_the_job_after_its_commit(situation: Situation) -> None:
    _task, session = situation.started()
    before = wakes(organizations.JOB)
    situation.step(session, "working")
    assert wakes(organizations.JOB) > before
    before = wakes(organizations.JOB)
    with situation.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task_attention SET updated_at = now()")
    assert wakes(organizations.JOB) == before


def test_the_persons_whose_numbers_moved_are_told_with_the_count(
    situation: Situation, newer: str, heard: Heard
) -> None:
    writer, reader = str(situation.scene.writer.id), str(situation.scene.reader.id)
    record = "UPDATE hub.task_attention SET category = %s, reason = %s WHERE org_id = %s AND reason = %s"
    situation.desk.execute(record, "needs_decision", "approval", newer, "question")
    settle(situation)
    assert heard.persons() == set()  # the same situation: no number moved
    situation.desk.execute(record, "working", "working", newer, "approval")
    with situation.hub.pool.connection() as connection, connection.transaction():
        counted = organizations.step(connection, situation.hub.clock())
        assert counted is not None
        assert ({str(person) for person in counted.persons}, heard.persons()) == ({writer}, set())
    assert heard.persons() == {writer}  # with the commit
    situation.desk.execute(record, "done", "closed", newer, "working")
    settle(situation)
    assert heard.persons() == {writer}
    # "Finished today" moves for every reader of the workgroup
    assert finished(situation, situation.scene.reader, newer) == ([], None)  # no member there: no number without it
    assert heard.persons() == {reader}
    situation.desk.execute(record, "done", "closed", situation.desk.org, "session_failed")
    settle(situation)
    assert {writer, reader} <= heard.persons()
    assert numbers(situation.scene.reader, "done", newer) == ([(str(situation.desk.org), 1)], None)
    settle(situation)
    assert (heard.persons(), marks(situation)) == (set(), set())


def test_the_frame_outlives_the_process_that_ends_with_the_commit_of_its_count(
    situation: Situation, newer: str, heard: Heard, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = str(situation.scene.writer.id)
    delete = "DELETE FROM hub.task_attention WHERE org_id = %s AND reason = 'question'"
    # one that ends before its commit counted nothing and told nobody: the mark stays
    situation.desk.execute(delete, newer)
    with situation.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert organizations.step(connection, situation.hub.clock()) is not None
    assert (heard.persons(), {mark[1] for mark in marks(situation)}) == (set(), {newer})

    def lost(_job: str, seconds: float) -> None:
        if seconds == organizations.NET_SECONDS:  # the first thing the worker does after the commit of the count
            raise KeyboardInterrupt

    monkeypatch.setattr(organizations, "next_pass", lost)
    with pytest.raises(KeyboardInterrupt):
        settle(situation)
    assert (heard.persons(), marks(situation)) == ({writer}, set())


def test_closed_tasks_are_told_to_the_readers_of_their_workgroup_and_to_whom_gains_or_loses_it(
    situation: Situation, newer: str, heard: Heard
) -> None:
    desk, writer, reader, wg = situation.desk, situation.scene.writer, situation.scene.reader, new_id()
    for actor in (writer, reader):
        finished(situation, actor, newer)
    assert heard.persons() == {str(writer.id), str(reader.id)}
    desk.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 1)", wg, desk.org)
    access = "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 1)"
    desk.execute(access, wg, writer.id)
    settle(situation)
    assert heard.persons() == {str(writer.id)}
    member = "SELECT count(*) FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND removed_seq IS NULL"
    assert desk.rows(member, desk.org, reader.id) == [(1,)]
    kind = ("done", "closed")
    situation.insert_record(situation.insert_task(wg, writer.id), wg, writer.id, kind, situation.hub.clock())
    settle(situation)
    assert (heard.persons(), numbers(reader, "done", newer)[0]) == ({str(writer.id)}, [])
    # a right to this workgroup moves "Finished today" and no stored number
    desk.execute(access, wg, reader.id)
    kept = desk.rows(KEPT)
    settle(situation)
    assert (heard.persons(), numbers(reader, "done", newer)[0]) == ({str(reader.id)}, [(str(desk.org), 1)])
    desk.execute("UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s AND user_id = %s", wg, reader.id)
    settle(situation)
    assert (heard.persons(), numbers(reader, "done", newer)[0]) == ({str(reader.id)}, [])
    assert desk.rows(KEPT) == kept


class Before:
    """A connection on which `change` commits elsewhere right before the statement `query` runs."""

    def __init__(self, connection: Any, query: str, change: Callable[[], None]) -> None:
        self.connection, self.query, self.change = connection, query, change

    def execute(self, query: str, *params: Any) -> Any:
        if query == self.query:
            self.change()
        return self.connection.execute(query, *params)


def test_a_person_whose_rights_change_between_the_reads_of_a_count_is_told_by_the_next_one_alone(
    situation: Situation, newer: str
) -> None:
    desk, writer = situation.desk, situation.scene.writer
    [(wg,)] = desk.rows("SELECT default_wg FROM hub.org WHERE id = %s", newer)
    task = situation.insert_task(wg, writer.id, org=newer)

    def change() -> None:
        desk.execute("UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s", wg)
        situation.insert_record(task, wg, writer.id, ("needs_decision", "question"), situation.hub.clock(), org=newer)

    def told(query: str) -> set[str]:
        with situation.hub.pool.connection() as connection, connection.transaction():
            used: Any = Before(connection, query, change)
            counted = organizations.step(used, situation.hub.clock())
        assert counted is not None
        return {str(person) for person in counted.persons}

    # a mark of the organization that moves no number
    desk.execute("UPDATE hub.task_attention SET reason = 'approval' WHERE org_id = %s AND reason = 'question'", newer)
    assert told(organizations._TASKS) == set()
    assert numbers(writer, "answer", desk.org) == ([], None)
    assert told("no such statement") == {str(writer.id)}
    assert numbers(writer, "answer", desk.org) == ([], 0)


def test_a_start_named_while_a_step_runs_leaves_nobody_with_too_many(situation: Situation) -> None:
    writer, desk, now = situation.scene.writer, situation.desk.org, situation.hub.clock()
    days = [now - timedelta(hours=hour) for hour in range(organizations.DAYS_KEPT + 1, 0, -1)]
    for since in days[:-1]:
        ask(writer, "done", desk, since=format_time(since))
    settle(situation)
    assert starts(situation, writer) == [(since, True) for since in days[:-1]]

    def named() -> None:
        ask(writer, "done", desk, since=format_time(days[-1]))

    with situation.hub.pool.connection() as connection, connection.transaction():
        used: Any = Before(connection, organizations._FRESH, named)
        counted = organizations.step(used, situation.hub.clock())
    assert counted is not None
    assert (counted.starts, starts(situation, writer)) == (1, [(since, True) for since in days[1:]])


async def _until(condition: Callable[[], object]) -> None:
    """Wait for `condition`, within the second every event has (CONTRIBUTING E-105)."""
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0.005)


def test_a_commit_reaches_the_page_at_once(situation: Situation, newer: str, heard: Heard) -> None:
    """The real job in its loop, whose interval is an hour: only an event begins a pass."""
    desk, writer = situation.desk, situation.scene.writer
    [job] = [item for item in JOBS if item.name == organizations.JOB]
    assert job.wakeable
    still = replace(job, interval_seconds=3600, initial_delay_seconds=3600)
    desk.online(situation.scene.device)  # the scene took longer than a heartbeat stays fresh
    _task, session = situation.started()
    settle(situation)
    heard.persons()

    async def run() -> list[Any]:
        jobs = job_runner.JobRunner(
            [still], situation.hub.app.state.hub, workers=1, start_offsets=job_runner.no_offsets
        )
        jobs.start()
        try:
            await _until(lambda: organizations.JOB in job_runner._LOOPS)
            await asyncio.to_thread(situation.step, session, "working")
            await _until(lambda: heard.persons(0.01))
            found = [await asyncio.to_thread(numbers, writer, "working", newer)]
            await asyncio.to_thread(desk.execute, "UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s", desk.wg)
            await _until(lambda: heard.persons(0.01))
            return [*found, await asyncio.to_thread(numbers, writer, "working", newer)]
        finally:
            await jobs.stop()

    assert asyncio.run(run()) == [([(str(desk.org), 1)], 1), ([], 0)]


def test_a_pass_that_does_not_come_through_looks_again_soon(
    situation: Situation, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, float]] = []
    soon = (organizations.JOB, organizations.SPACING_SECONDS)
    monkeypatch.setattr(organizations, "next_pass", lambda job, seconds: asked.append((job, seconds)))
    again, net = (organizations.JOB, organizations.AGAIN_SECONDS), (organizations.JOB, organizations.NET_SECONDS)
    settle(situation)
    assert asked == [again, net]  # the last call of a pass counts
    asked.clear()
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (organizations.LOCK,))
        settle(situation)
    assert asked == [again, soon]  # the process that counts may have read its marks before
    asked.clear()
    monkeypatch.setattr(organizations, "step", lambda _connection, _now: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        settle(situation)
    assert asked == [again]


def test_marks_the_timer_finds_are_a_defect_of_the_event_path(
    situation: Situation, newer: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events = [0]
    monkeypatch.setattr(organizations, "wakes", lambda _job: events[0])
    monkeypatch.setattr(organizations, "_PASSES", organizations._Passes())

    def found(*, event: bool, late: bool = False) -> bool:
        """A change, a pass that an event began or the timer, and the pass after it (`late`: woken by the event)."""
        caplog.clear()
        situation.desk.execute(
            "UPDATE hub.task_attention SET reason = CASE reason WHEN 'question' THEN 'approval' ELSE 'question' END"
            " WHERE org_id = %s AND category = 'needs_decision'",
            newer,
        )
        events[0] += event
        assert settle(situation) > 0
        assert "defect of the event path" not in caplog.text  # its wake may still be on its way
        events[0] += late
        settle(situation)
        return "defect of the event path" in caplog.text

    assert not found(event=False)  # the first pass of a process finds what came before it
    assert found(event=False)
    assert not found(event=True)
    assert not found(event=False, late=True)
    # a pass that fails leaves its marks to the next one
    with monkeypatch.context() as broken:
        broken.setattr(organizations, "step", lambda _connection, _now: 1 / 0)
        events[0] += 1
        with pytest.raises(ZeroDivisionError):
            settle(situation)
    assert not found(event=False)


def test_a_change_during_the_count_keeps_its_mark(situation: Situation, newer: str, migrated_db: HubDatabase) -> None:
    writer, desk = situation.scene.writer, str(situation.desk.org)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        with other.transaction():
            other.execute("DELETE FROM hub.task_attention WHERE org_id = %s", (newer,))
            settle(situation)
            assert numbers(writer, "answer", desk) == ([(newer, 2)], 1)  # not committed: as before
        assert {mark[1] for mark in marks(situation)} == {newer}
        # another process counts: this one leaves the marks alone
        with other.transaction():
            other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (organizations.LOCK,))
            assert settle(situation) == 0
        assert marks(situation)
    assert settle(situation) > 0
    assert numbers(writer, "answer", desk) == ([], 0)


def test_many_marks_and_organizations_are_counted_in_steps(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(organizations, "MARKS_MAX", 2)
    monkeypatch.setattr(organizations, "ORGS_MAX", 1)
    newer, writer, desk = _scene(situation), situation.scene.writer, situation.desk

    def waiting(queue: str) -> int:
        [(count,)] = desk.rows(f"SELECT count(*) FROM hub.{queue}")
        assert count > 2
        return int(count)

    expected = waiting("attention_org_due") + waiting(DONE_DUE)
    assert settle(situation) == expected
    assert numbers(writer, "answer", str(desk.org)) == ([(newer, 2)], 1)
    for revoked in (99, None, 99):
        desk.execute("UPDATE hub.wg_access SET revoked_seq = %s WHERE user_id = %s", revoked, writer.id)
    old_step(situation)
    expected = waiting(DONE_DUE)
    assert settle(situation) == expected
    assert marks(situation, DONE_DUE) == set()


def test_the_migration_marks_everybody_and_the_first_pass_counts(
    situation: Situation, newer: str, owner: psycopg.Connection[Any]
) -> None:
    desk, writer = situation.desk, situation.scene.writer
    kept = desk.rows(KEPT)
    assert kept
    owner.execute("DROP FUNCTION hub.attention_org_mark() CASCADE")
    owner.execute("DROP TABLE hub.attention_org_total, hub.attention_org_due")
    migrate(situation, owner, STEM)
    assert (marks(situation), numbers(writer, "answer", desk.org)) == ({(None, None, None)}, ([], None))
    settle(situation)
    assert (desk.rows(KEPT), numbers(writer, "answer", desk.org)) == (kept, ([(newer, 2)], 1))


def test_the_migration_of_finished_today_takes_over_the_marks_that_stand(
    situation: Situation, newer: str, owner: psycopg.Connection[Any]
) -> None:
    desk, writer = situation.desk, situation.scene.writer
    [(wg,)] = desk.rows("SELECT default_wg FROM hub.org WHERE id = %s", newer)
    owner.execute("DROP FUNCTION hub.attention_org_done_mark() CASCADE")
    owner.execute("DROP FUNCTION hub.attention_org_since() CASCADE")
    owner.execute("DROP TABLE hub.attention_org_done, hub.attention_org_day, hub.attention_org_done_due")
    desk.execute("UPDATE hub.task_attention SET reason = 'approval' WHERE org_id = %s AND reason = 'question'", newer)
    desk.execute("UPDATE hub.task_attention SET reason = 'idle' WHERE org_id = %s AND reason = 'closed'", newer)
    desk.execute("UPDATE hub.wg_access SET revoked_seq = 99 WHERE wg_id = %s", wg)
    stood = {(None, newer, None), (None, newer, str(wg)), (str(writer.id), None, None)}
    assert marks(situation) == stood
    migrate(situation, owner, "20270102100020_attention_org_done")
    assert (marks(situation), marks(situation, DONE_DUE)) == (stood, of_done(stood))
    old_step(situation)
    assert numbers(writer, "done", desk.org) == ([], None)
    settle(situation)
    assert (numbers(writer, "done", desk.org), marks(situation, DONE_DUE)) == (([], 0), set())
