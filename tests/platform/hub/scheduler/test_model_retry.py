"""U-HUB-scheduler (model-access continuation, KOR-49, ADR-079 section 4, rule E-05): a main session that failed for
want of a model access gets the hub's next attempt once its owner stores the credential that serves it, of either agent
program - in the transaction that stores the credential, or at once when the credential arrived while the start ran -
which takes over the undelivered prompts exactly as the capacity retry does; nothing else starts an attempt: no
credential of another kind, no other failure of a pinned combination, no change that is no login.

The credentials of both programs act alike and leave the same audit rows (owner order of 2026-12-27)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import load
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_kinds, model_retry, recovery
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.scheduler.access_cases import (
    CASES,
    FIRST,
    FIRST_PINNED,
    FIRST_SUBSCRIPTION,
    PROGRAMS,
    RELEASES,
    SECOND,
    WALKS,
    Case,
    further,
    lacking,
    started,
    stored,
    walked,
)
from tests.platform.hub.scheduler.test_capacity_refusal import first_prompt, mains, pending
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

REASON = "model_access_unavailable"
"""The reason of the attempt's first transition, for a task of either program."""
every_case = pytest.mark.parametrize("case", CASES.values(), ids=CASES)
both_programs = pytest.mark.parametrize("case", PROGRAMS.values(), ids=PROGRAMS)


def _store(desk: Desk, owner: str, kind: str) -> int:
    """What `PUT /v1/me/credentials/{kind}` does after storing the record: the continuation, then the effects, whose
    signal has the scheduler's worker place the attempts right after the answer (ADR-2431), waited for here."""
    now = desk.hub.clock.advance(1)
    stored(desk, owner, kind, now)
    effects = Effects()
    with desk.hub.pool.connection() as connection, connection.transaction():
        created = model_retry.after_credential(connection, UUID(owner), kind, now, effects)
    scheduler_signals.bind(desk.hub.app.state.hub)
    effects.flush()
    scheduler_signals.wait()
    return created


def _forget(desk: Desk, owner: str, kind: str) -> None:
    """The owner removed the stored credential, so a session that fails next has none (no attempt of HOT-51 either)."""
    desk.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s", owner, kind)


def _earlier_write(desk: Desk, owner: str) -> None:
    """The write of a credential of the first program by a hub from before `kinds`: its mark leaves the column as it
    is."""
    at = desk.hub.clock.advance(1)
    stored(desk, owner, FIRST.kind, at)
    desk.execute(
        "INSERT INTO hub.model_retry_due (owner_id, written_at) VALUES (%s, %s) ON CONFLICT (owner_id) DO UPDATE"
        " SET written_at = GREATEST(hub.model_retry_due.written_at, EXCLUDED.written_at), done_at = NULL,"
        " writes = hub.model_retry_due.writes + 1, after_at = DEFAULT, after_id = DEFAULT, raised_ids = DEFAULT,"
        " failures = DEFAULT, due_at = DEFAULT",
        owner,
        at,
    )


def _kinds(desk: Desk) -> list[str]:
    [(kinds,)] = desk.rows("SELECT ARRAY(SELECT jsonb_object_keys(kinds) ORDER BY 1) FROM hub.model_retry_due")
    return list(kinds)


def _attempts(desk: Desk, first: str) -> list[tuple[str, tuple[Any, ...]]]:
    """The audit rows of every attempt after the session `first`: the action, then `(actor_kind, actor_id, target_id,
    detail)`."""
    actions = ("session.requested", "session.recovered")
    return [(action, row) for action in actions for row in audit_rows(desk, action) if row[2] != first]


def _requested(session: str, reason: str) -> tuple[str, tuple[Any, ...]]:
    detail = {"reason": reason, "model_access": None, "model_id": None}
    return "session.requested", ("hub", None, session, detail)


def _failed(desk: Desk, case: Case, detail: str = "credential") -> tuple[str, str]:
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    lacking(desk, case, first, detail=detail)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("failed", case.reason)
    return task, first


@every_case
def test_a_stored_model_credential_continues_the_task(desk: Desk, published: MemoryPublisher, case: Case) -> None:
    task, first = _failed(desk, case)
    published.clear()
    assert _store(desk, desk.scene.writer.id, case.kind) == 1
    found = mains(desk, task)
    assert [(state, reason) for _, state, _, reason in found] == [("failed", None), ("requested", REASON)]
    second = found[1][0]
    assert desk.rows(
        "SELECT result, target_kind, target_id, detail->>'reason' FROM hub.audit WHERE action = 'session.requested'"
        " AND session_id = %s",
        second,
    ) == [("ok", "session", str(second), REASON)]
    assert pending(desk, task) == {first: [first_prompt(desk, task)], second: [first_prompt(desk, task)]}
    assert hints(published, kind="session.start") == [{"type": "session.start", "session_id": second}]
    assert desk.task(task)["state"] == "starting"
    assert _store(desk, desk.scene.writer.id, case.kind) == 0  # the task is no longer failed: nothing more


@both_programs
def test_other_credentials_and_other_owners_start_nothing(desk: Desk, case: Case) -> None:
    task, _first = _failed(desk, case)
    assert _store(desk, desk.scene.writer.id, "github") == 0
    assert _store(desk, desk.scene.reader.id, case.kind) == 0
    assert len(mains(desk, task)) == 1


@pytest.mark.parametrize("in_request", [3, 0], ids=["in the request", "on the worker"])
@pytest.mark.parametrize(
    ("kind", "served"),
    [
        ("claude_subscription", [FIRST, FIRST_PINNED]),
        ("anthropic_api_key", [FIRST]),
        ("openai_subscription", [SECOND]),
        ("openai_api_key", []),
    ],
)
def test_a_login_continues_only_the_tasks_it_serves(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, kind: str, served: list[Case], in_request: int
) -> None:
    """A task that is not pinned, one pinned to the first and one to the second program's subscription wait: the stored
    kind continues those it gives an access, in the request and on the worker alike, and no other gets an attempt."""
    monkeypatch.setattr(model_retry, "IN_REQUEST", in_request)
    tasks = {case: _failed(desk, case)[0] for case in (FIRST, FIRST_PINNED, SECOND)}
    _store(desk, desk.scene.writer.id, kind)
    assert [case for case, task in tasks.items() if len(mains(desk, task)) == 2] == served
    assert desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL") == [(0,)]


def test_a_task_that_is_not_pinned_follows_its_owners_preference(desk: Desk) -> None:
    task, _first = _failed(desk, FIRST)
    writer = desk.scene.writer.id
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, updated_at) VALUES (%s, 'subscription', %s)"
        " ON CONFLICT (user_id) DO UPDATE SET model_access = EXCLUDED.model_access",
        writer,
        desk.hub.clock(),
    )
    assert _store(desk, writer, "anthropic_api_key") == 0
    assert len(mains(desk, task)) == 1
    assert _store(desk, writer, "claude_subscription") == 1


@pytest.mark.parametrize("detail", ["device_runtime", "relay", "feature_off", "subagents", "profile", "restore"])
def test_a_combination_that_misses_something_else_is_not_continued(desk: Desk, detail: str) -> None:
    task, _first = _failed(desk, SECOND, detail)
    assert _store(desk, desk.scene.writer.id, SECOND.kind) == 0
    assert len(mains(desk, task)) == 1


def test_the_writes_of_both_programs_share_one_mark(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mark names each written kind with its time: the login of one program neither ends what the login of the
    other left nor continues an attempt of the other that failed again since its own login."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    writer, context = desk.scene.writer.id, desk.hub.app.state.hub
    second, _session = _failed(desk, SECOND)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    assert _store(desk, writer, SECOND.kind) == 0
    # a login of the first program that finds nothing of its own leaves the mark of the second open
    monkeypatch.setattr(model_retry, "IN_REQUEST", 2)
    assert _store(desk, writer, FIRST.kind) == 0
    assert desk.rows("SELECT done_at, ARRAY(SELECT jsonb_object_keys(kinds)) FROM hub.model_retry_due") == [
        (None, [SECOND.kind])
    ]
    _forget(desk, writer, FIRST.kind)
    first, _session = _failed(desk, FIRST)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    # stored again, the first program's credential joins the open mark
    assert _store(desk, writer, FIRST.kind) == 0
    assert desk.rows("SELECT ARRAY(SELECT jsonb_object_keys(kinds) ORDER BY 1) FROM hub.model_retry_due") == [
        ([FIRST.kind, SECOND.kind],)
    ]
    assert model_retry.continue_later(context, UUID(writer)) == 2
    assert [len(mains(desk, task)) for task in (first, second)] == [2, 2]
    # done: the next write starts a mark of its own kind only
    assert _kinds(desk) == []
    _forget(desk, writer, SECOND.kind)
    third, _session = _failed(desk, SECOND)
    _forget(desk, writer, FIRST.kind)
    fourth, _session = _failed(desk, FIRST)
    assert _store(desk, writer, FIRST.kind) == 0
    assert _kinds(desk) == [FIRST.kind]
    assert model_retry.continue_later(context, UUID(writer)) == 1
    assert [len(mains(desk, task)) for task in (third, fourth)] == [1, 2]


@both_programs
def test_a_login_none_of_the_waiting_tasks_waits_for_leaves_no_mark(desk: Desk, case: Case) -> None:
    """However many tasks of the other program wait: a hub from before `kinds` reads only the time of a mark, so one
    would have it try them all."""
    other = SECOND if case is FIRST else FIRST
    tasks = [_failed(desk, other)[0] for _ in range(model_retry.IN_REQUEST + 2)]
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    assert desk.rows("SELECT count(*) FROM hub.model_retry_due") == [(0,)]
    assert [len(mains(desk, task)) for task in tasks] == [1] * len(tasks)


@pytest.mark.parametrize("batch", [20, 2], ids=["among the tasks read", "behind them"])
@both_programs
def test_a_task_behind_those_of_the_other_program_is_continued(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case, batch: int
) -> None:
    """The write reads at most `RETRY_BATCH + 1` tasks: a task it serves is never lost, also when it did not read it."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", batch)
    other = SECOND if case is FIRST else FIRST
    tasks = [_failed(desk, found)[0] for found in (other, other, other, case)]
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    assert [len(mains(desk, task)) for task in tasks] == [1, 1, 1, 2]
    assert desk.rows("SELECT done_at IS NULL FROM hub.model_retry_due") == [(False,)]


def test_a_mark_without_kinds_is_one_of_the_first_program(desk: Desk) -> None:
    """A mark a hub from before the column wrote: the first program's kinds at its time."""
    tasks = [_failed(desk, case)[0] for case in (FIRST, SECOND)]
    writer = desk.scene.writer.id
    _earlier_write(desk, writer)
    assert model_retry.continue_later(desk.hub.app.state.hub, UUID(writer)) == 1
    assert [len(mains(desk, task)) for task in tasks] == [2, 1]


def test_a_write_keeps_what_an_earlier_hub_marked(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The login of the second program joins an open mark without kinds: the first program's task stays marked."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    writer = desk.scene.writer.id
    tasks = [_failed(desk, case)[0] for case in (FIRST, SECOND)]
    _earlier_write(desk, writer)
    assert _store(desk, writer, SECOND.kind) == 0
    assert _kinds(desk) == sorted([*model_kinds.FIRST_KINDS, SECOND.kind])
    assert model_retry.continue_later(desk.hub.app.state.hub, UUID(writer)) == 2
    assert [len(mains(desk, task)) for task in tasks] == [2, 2]


@pytest.mark.parametrize("done", [False, True], ids=["open", "done"])
def test_an_earlier_hub_writes_a_mark_with_kinds(desk: Desk, monkeypatch: pytest.MonkeyPatch, done: bool) -> None:
    """A hub from before `kinds` writes a mark this one wrote for the second program, open or done: it stands for the
    first program's kinds at its time, and the second's keeps its own, so no later task of the second continues."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    writer, context = desk.scene.writer.id, desk.hub.app.state.hub
    second, _session = _failed(desk, SECOND)
    assert _store(desk, writer, SECOND.kind) == 0
    login = desk.hub.clock()
    if done:
        assert model_retry.continue_later(context, UUID(writer)) == 1
    assert _kinds(desk) == ([] if done else [SECOND.kind])
    _forget(desk, writer, SECOND.kind)
    later, first = (_failed(desk, case)[0] for case in (SECOND, FIRST))
    stored(desk, writer, SECOND.kind, login)  # the login of the mark, which `later` did not count when it failed
    _earlier_write(desk, writer)
    assert model_retry.continue_later(context, UUID(writer)) == (1 if done else 2)
    assert [len(mains(desk, task)) for task in (second, later, first)] == [2, 1, 2]


@both_programs
def test_a_write_that_leaves_nothing_closes_the_mark(desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    """The mark is done and names no kind any more."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    writer = desk.scene.writer.id
    task, _session = _failed(desk, case)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    assert _store(desk, writer, case.kind) == 0
    assert _kinds(desk) == [case.kind]
    monkeypatch.setattr(model_retry, "IN_REQUEST", 2)
    assert _store(desk, writer, case.kind) == 1
    assert desk.rows("SELECT done_at IS NULL FROM hub.model_retry_due") == [(False,)]
    assert (_kinds(desk), len(mains(desk, task))) == ([], 2)


@both_programs
def test_a_login_removed_before_its_mark_is_worked_off_starts_nothing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case
) -> None:
    """The write leaves the task to the worker and its owner removes the only login first: an attempt would find no
    access again. The mark is done, and the next login continues the task."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    writer, context = desk.scene.writer.id, desk.hub.app.state.hub
    task, _session = _failed(desk, case)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    assert _store(desk, writer, case.kind) == 0
    _forget(desk, writer, case.kind)
    assert model_retry.continue_later(context, UUID(writer)) == 0
    assert (_kinds(desk), len(mains(desk, task))) == ([], 1)
    assert _store(desk, writer, case.kind) == 0
    assert model_retry.continue_later(context, UUID(writer)) == 1
    assert len(mains(desk, task)) == 2


@pytest.mark.parametrize("behind", ["another task", "none"])
@pytest.mark.parametrize("serves", [True, False], ids=["served", "not served"])
@both_programs
def test_a_hosted_orchestrator_beyond_the_request_leaves_a_mark_only_for_a_login_that_serves_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case, serves: bool, behind: str
) -> None:
    """The write judges it as those it continues itself (`model_kinds.pooled`); a further task the login serves leaves
    the mark whatever the orchestrator says, and then it is not read in the request."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    first, second = (_failed(desk, case)[0] for _ in range(model_retry.IN_REQUEST))
    hosted, session = _failed(desk, case)
    profile = Jsonb(BUILTIN[ORCHESTRATOR].as_json())
    desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", profile, hosted)
    others = [_failed(desk, case)[0]] if behind == "another task" else []
    asked: list[bool] = []

    def pooled(_connection: Any, failed: Any, **_options: Any) -> dict[UUID, model_kinds.Served]:
        asked.append(UUID(session) in failed)
        return {UUID(session): model_kinds.Served(serves)} if asked[-1] else {}

    monkeypatch.setattr(model_kinds, "pooled", pooled)
    assert _store(desk, desk.scene.writer.id, case.kind) == model_retry.IN_REQUEST
    assert asked == [not others]
    marked = serves or bool(others)
    assert desk.rows("SELECT count(*) FROM hub.model_retry_due WHERE done_at IS NULL") == [(int(marked),)]
    if marked:
        context, writer = desk.hub.app.state.hub, UUID(desk.scene.writer.id)
        assert model_retry.continue_later(context, writer) == serves + len(others)
    counted = [len(mains(desk, task)) for task in (first, second, hosted, *others)]
    assert counted == [2, 2, 1 + serves, *[2] * len(others)]


@pytest.mark.parametrize("in_request", [2, 0], ids=["in the write", "after the answer"])
@both_programs
def test_a_login_continues_a_hosted_orchestrator_only_with_a_subscription_that_serves_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case, in_request: int
) -> None:
    """While an organization serves it on every device (`model_kinds.pooled`) its owner's own login starts nothing."""
    task, first = _failed(desk, case)
    monkeypatch.setattr(model_retry, "IN_REQUEST", in_request)
    for serves, sessions in ((False, 1), (True, 2)):
        found = {UUID(first): model_kinds.Served(serves)}
        monkeypatch.setattr(model_kinds, "pooled", lambda *_a, found=found, **_k: found)
        _store(desk, desk.scene.writer.id, case.kind)
        assert len(mains(desk, task)) == sessions


@pytest.mark.parametrize("in_request", [2, 0], ids=["in the write", "after the answer"])
@both_programs
def test_an_own_login_continues_a_hosted_orchestrator_only_with_a_kind_a_device_uses(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case, in_request: int
) -> None:
    """Where some device uses the owner's own access (`model_kinds.Served.own`), the kind that was stored decides."""
    task, first = _failed(desk, case)
    other = SECOND if case is FIRST else FIRST
    monkeypatch.setattr(model_retry, "IN_REQUEST", in_request)
    for kind, sessions in ((other.kind, 1), (case.kind, 2)):
        found = {UUID(first): model_kinds.Served(False, frozenset({kind}))}
        monkeypatch.setattr(model_kinds, "pooled", lambda *_a, found=found, **_k: found)
        _store(desk, desk.scene.writer.id, case.kind)
        assert len(mains(desk, task)) == sessions


@both_programs
def test_a_login_that_does_not_serve_a_hosted_orchestrator_leaves_the_mark_of_the_one_that_does(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case
) -> None:
    """The refused task waits for another login, which the open mark may name: the mark is not closed too early."""
    task, first = _failed(desk, case)
    writer, now = desk.scene.writer.id, desk.hub.clock.advance(1)
    named = model_retry.ORG_KIND + case.kind
    desk.execute(model_retry.MARK_SQL, writer, now, named, now)
    found = {UUID(first): model_kinds.Served(False)}
    monkeypatch.setattr(model_kinds, "pooled", lambda *_args, **_options: found)
    assert _store(desk, writer, case.kind) == 0
    assert desk.rows("SELECT done_at IS NULL FROM hub.model_retry_due") == [(True,)]
    assert (_kinds(desk), len(mains(desk, task))) == ([named], 1)


@pytest.mark.parametrize("case", [FIRST_SUBSCRIPTION, FIRST_PINNED, SECOND], ids=["first", "first, pinned", "second"])
def test_a_login_of_an_organization_continues_the_hosted_orchestrators_of_its_members(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case
) -> None:
    """The write marks a member with a waiting hosted orchestrator and creates nothing itself; the worker continues that
    task and no other one of the member. A credential that is no subscription and a login of an organization the owner
    is no member of mark nobody."""
    hosted, _first = _failed(desk, case)
    other, _second = _failed(desk, case)
    profile = Jsonb(BUILTIN[ORCHESTRATOR].as_json())

    def login(org: str, kind: str) -> list[tuple[Any, ...]]:
        """The marks right after the write, then the worker's pass."""
        now, effects = desk.hub.clock.advance(1), Effects()
        with desk.hub.pool.connection() as connection, connection.transaction():
            model_retry.after_org_credential(connection, UUID(org), kind, now, effects)
        found = desk.rows("SELECT owner_id::text, kinds FROM hub.model_retry_due WHERE done_at IS NULL")
        scheduler_signals.bind(desk.hub.app.state.hub)
        effects.flush()
        scheduler_signals.wait()
        return [(owner, set(kinds)) for owner, kinds in found]

    def pooled(_connection: Any, failed: Any, **_options: Any) -> dict[UUID, model_kinds.Served]:
        return {session: model_kinds.Served(True) for session, facts in failed.items() if facts["hosted"]}

    monkeypatch.setattr(model_kinds, "pooled", pooled)
    assert login(desk.org, case.kind) == []  # no hosted orchestrator waits
    desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", profile, hosted)
    assert login(desk.org, "anthropic_api_key") == login(new_id(), case.kind) == []
    assert login(desk.org, case.kind) == [(desk.scene.writer.id, {model_retry.ORG_KIND + case.kind})]
    assert (len(mains(desk, hosted)), len(mains(desk, other))) == (2, 1)
    assert desk.rows("SELECT done_at IS NULL, kinds FROM hub.model_retry_due") == [(False, {})]


@pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES)
@pytest.mark.parametrize("case", WALKS.values(), ids=WALKS)
def test_a_login_in_a_record_by_its_id_continues_the_tasks_the_record_serves(
    desk: Desk, case: Case, release: str | None
) -> None:
    """`model_retry.after_own_record`: the write marks the owner and creates nothing itself; the worker continues a task
    only when the record's use serves it. Without a waiting task, and for a kind that is no subscription, it leaves no
    mark."""
    owner = desk.scene.writer.id

    def login(kind: str) -> list[tuple[Any, ...]]:
        """The marks right after the write, then the worker's pass."""
        now, effects = desk.hub.clock.advance(1), Effects()
        if kind == case.kind:
            further(desk, case, owner, now, release)
        with desk.hub.pool.connection() as connection, connection.transaction():
            model_retry.after_own_record(connection, UUID(owner), kind, now, effects)
        found = desk.rows("SELECT owner_id::text, kinds FROM hub.model_retry_due WHERE done_at IS NULL")
        scheduler_signals.bind(desk.hub.app.state.hub)
        effects.flush()
        scheduler_signals.wait()
        return [(marked, set(kinds)) for marked, kinds in found]

    task, _first = _failed(desk, case)
    assert login("anthropic_api_key") == []
    assert login(case.kind) == [(owner, {case.kind})]
    assert len(mains(desk, task)) == (2 if walked(release) else 1)
    assert desk.rows("SELECT done_at IS NULL, kinds FROM hub.model_retry_due") == [(False, {})]
    desk.execute("UPDATE hub.task SET state = 'idle', state_reason = NULL WHERE id = %s", task)
    assert login(case.kind) == []  # nobody waits


@pytest.mark.parametrize("written", ["its own", "the other program's"])
@both_programs
def test_a_credential_that_arrived_while_the_start_ran_continues_at_once(desk: Desk, case: Case, written: str) -> None:
    """`model_retry.planned`, with the audit row of its attempt."""
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    kind = case.kind if written == "its own" else (SECOND if case is FIRST else FIRST).kind
    stored(desk, desk.scene.writer.id, kind, desk.hub.clock.advance(1))
    lacking(desk, case, first)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    rows = mains(desk, task)
    found = [(state, reason) for _, state, _, reason in rows]
    if written == "its own":
        assert found == [("failed", None), ("requested", REASON)]
        assert desk.task(task)["state"] == "starting"
        assert _attempts(desk, first) == [_requested(rows[1][0], REASON)]
    else:
        assert found == [("failed", None)]
        assert _attempts(desk, first) == []


@pytest.mark.parametrize("waits", ["the failure", "the worker"])
def test_nobody_waits_for_the_audit_lock_behind_the_owners(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, waits: str
) -> None:
    """A part of an outbox push holds the audit lock when a session's failure asks for the owner's lock: while another
    writer holds the audit lock, neither the failure nor the worker's attempt holds the owner's (`lock_owner`)."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)  # the worker never runs
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    writer = desk.scene.writer.id
    act: Callable[[], object]
    if waits == "the worker":
        task, _first = _failed(desk, FIRST)
        assert _store(desk, writer, FIRST.kind) == 0
        act = partial(model_retry.continue_later, desk.hub.app.state.hub, UUID(writer))
    else:
        task, first = started(desk, FIRST)
        [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
        on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
        desk.walk(first, "vm_assigning", device=on)
        desk.hub.clock.advance(1)
        act = partial(desk.transition, first, "failed", FIRST.reason, device=on)
    pool = desk.hub.pool
    with ThreadPoolExecutor(1) as beside:
        with pool.connection() as other, other.transaction():
            other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
            done = beside.submit(act)
            until_waiting(pool, what=f"{waits} (for the audit lock)")
            free = other.execute(
                "SELECT pg_try_advisory_xact_lock(%s, hashtext(%s::text))", (model_retry.OWNER_LOCK, writer)
            ).fetchone()
        done.result(30)
    assert free == (True,)
    assert len(mains(desk, task)) == (2 if waits == "the worker" else 1)


@pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES)
@pytest.mark.parametrize("case", WALKS.values(), ids=WALKS)
def test_a_further_subscription_that_arrived_counts_only_when_it_serves_the_task(
    desk: Desk, case: Case, release: str | None
) -> None:
    """`model_retry.planned`: a further subscription stored while the start ran continues the task only when the walk
    may take it (`walked`)."""
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    further(desk, case, desk.scene.writer.id, desk.hub.clock.advance(1), release)
    lacking(desk, case, first)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    expected = [("failed", None), ("requested", REASON)] if walked(release) else [("failed", None)]
    assert [(state, reason) for _, state, _, reason in mains(desk, task)] == expected


@pytest.mark.parametrize("case", WALKS.values(), ids=WALKS)
def test_a_further_subscription_the_hub_cannot_verify_starts_nothing(desk: Desk, case: Case) -> None:
    """Released to the task's organization, but signed by a stranger: the access decision takes no such record."""
    task, first = _failed(desk, case)
    further(desk, case, desk.scene.writer.id, desk.hub.clock.advance(1), "own", forged=True)
    waiting = model_kinds.Waiting(UUID(desk.org), UUID(desk.scene.writer.id), frozenset({case.kind}))
    with desk.hub.pool.connection() as connection:
        assert model_kinds.released(connection, {UUID(first): waiting}, since_start=True) == set()
    further(desk, case, desk.scene.writer.id, desk.hub.clock.advance(1), "own")
    with desk.hub.pool.connection() as connection:
        found = model_kinds.released(connection, {UUID(first): waiting}, since_start=True)
    assert found == ({UUID(first)} if walked("own") else set())
    assert len(mains(desk, task)) == 1


@both_programs
def test_the_device_an_operator_chose_restricts_a_task(desk: Desk, monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    """`model_kinds._restricted`: each task an operator placed by hand with the kind of its device; a stored device
    nobody with that role chose (`load.pinned_tasks`) and a task without one restrict nothing."""
    tasks = [_failed(desk, case) for _ in range(4)]
    platform, other = desk.scene.device.id, desk.scene.other_device.id
    desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", platform)
    for (task, _session), device in zip(tasks, (platform, other, other), strict=False):
        desk.execute("UPDATE hub.task SET placement_device_id = %s WHERE id = %s", device, task)
    chosen = {UUID(task) for task, _session in tasks[:2]}
    monkeypatch.setattr(load, "pinned_tasks", lambda _connection, asked: chosen & set(asked))
    sessions = [UUID(session) for _task, session in tasks]
    with desk.hub.pool.connection() as connection:
        assert model_kinds._restricted(connection, sessions) == {sessions[0]: True, sessions[1]: False}


@both_programs
def test_an_older_credential_gets_the_platforms_own_attempt(desk: Desk, case: Case) -> None:
    """A credential stored before the session started is the one the device could not use - a lost or unreadable
    model sign-in, the platform's own failure (HOT-51, ADR-371): not the attempt of ADR-079 (that one follows the
    owner's next write), but the platform's automatic next attempt, within its limit (no loop)."""
    stored(desk, desk.scene.writer.id, case.kind, desk.hub.clock())
    desk.hub.clock.advance(1)
    task, first = started(desk, case)
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", first)
    on = desk.scene.device if device == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    lacking(desk, case, first)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", case.reason, device=on)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    assert desk.rows(
        "SELECT recovery_cause, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1)"
        " FROM hub.session s WHERE s.task_id = %s AND s.recovery_of = %s",
        task,
        first,
    ) == [(case.reason, "platform_recovery")]
    attempt = mains(desk, task)[1][0]
    [(not_before,)] = desk.rows("SELECT not_before FROM hub.session WHERE id = %s", attempt)
    recovered = {
        "from_session": first,
        "cause": case.reason,
        "attempt": 1,
        "attempts": recovery.MAX_ATTEMPTS,
        "not_before": format_time(not_before),
    }
    assert _attempts(desk, first) == [
        _requested(attempt, "platform_recovery"),
        ("session.recovered", ("hub", None, attempt, recovered)),
    ]


@both_programs
def test_a_failure_without_pending_prompts_or_a_closed_task_starts_nothing(desk: Desk, case: Case) -> None:
    task, first = _failed(desk, case)
    # the prompt counts as delivered (a transition into `working`): nothing is pending, so there is no attempt
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %s, max(seq) + 1, 'working', now(), now() FROM hub.session_transition WHERE session_id = %s",
        first,
        first,
    )
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert _store(desk, desk.scene.writer.id, case.kind) == 0
    assert len(mains(desk, task)) == 1
