"""U-HUB-sessions (`agent_hub.contexts.start_failures.offered_many`, ADR-1191): the device state reads the checkpoint
offers of all its main sessions in at most five statements, whatever their number, and every answer is exactly the one
`offered` gives for the session alone - every branch in one batch, across tasks: no checkpoint; the newest with and
without a family; the pinned one while complete, else the newest (gone, or its session overflowed); refused for a
crossed family (a failure `model_not_allowed` or a model of the other family), for an overflow, for two failed starts
and for one failed start of the previous start - also with a start in between that ran no agent -; offered after one
failed start of an earlier one; and two main sessions of one task, whose shared failure counts once."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast
from uuid import uuid4

from agent_hub.contexts import start_failures
from agent_hub.sessions.derive import CAPACITY_EXHAUSTED
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.tasks.support import Desk

MAX_STATEMENTS = 5
"""Pinned, newest, the checkpoints' sessions, the failures and the previous starts (`offered_many`)."""


@dataclass
class _Scene:
    """The main sessions of every branch (`(task, session, restore_object)`) and what each must be answered:
    `("context", object_id, family)`, `("refused", context_refused)` or `(None, None)`."""

    desk: Desk
    mains: list[tuple[str, str, object]] = field(default_factory=list)
    expected: dict[str, Any] = field(default_factory=dict)

    def ask(self, task: str, session: str, pin: object, wanted: Any) -> None:
        self.mains.append((task, session, pin))
        self.expected[session] = wanted

    def with_checkpoint(self) -> tuple[str, str, str]:
        """A task whose first main session saved a checkpoint."""
        task, first = self.desk.started()
        return task, first, context_object(self.desk, task, first)


def _ended(desk: Desk, session: str, state: str = "stopped", reason: str | None = None, *, worked: bool = True) -> None:
    """The session ended `state` with `reason`; `worked`: it worked before."""
    desk.execute(
        "UPDATE hub.session SET state = %s, state_reason = %s, ended_at = created_at,"
        " first_working_at = CASE WHEN %s THEN created_at END WHERE id = %s",
        state,
        reason,
        worked,
        session,
    )


def _main(desk: Desk, template: str, seconds: int) -> str:
    """A further main session of the template's task, created `seconds` after the template."""
    session = str(uuid4())
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, agent_kind,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'requested', agent_kind,"
        " created_at + make_interval(secs => %s) FROM hub.session WHERE id = %s",
        session,
        seconds,
        template,
    )
    return session


def _failed_from(desk: Desk, task: str, session: str, checkpoint: str) -> None:
    """The session's start failed from the checkpoint (`start_failures.record`)."""
    desk.execute(
        "INSERT INTO hub.context_start_failure (session_id, task_id, object_id, failed_at) VALUES (%s, %s, %s, %s)",
        session,
        task,
        checkpoint,
        desk.hub.clock(),
    )


class _Counted:
    """A connection that counts the statements run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **options: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **options)

    def pipeline(self) -> Any:
        return self.connection.pipeline()


def _offered(scene: _Scene) -> None:
    """No checkpoint; the newest, with the family of its session's binding and without; the pinned one while complete,
    else the newest (the pin is gone, or its session overflowed)."""
    desk = scene.desk
    task, first = desk.started()
    scene.ask(task, first, None, (None, None))
    for family in ("openrouter", None):
        task, first, checkpoint = scene.with_checkpoint()
        desk.execute("UPDATE hub.session SET bound_family = %s WHERE id = %s", family, first)
        _ended(desk, first)
        scene.ask(task, _main(desk, first, 10), None, ("context", checkpoint, family))
    for pin in ("complete", "gone", "overflowed"):
        task, first, older = scene.with_checkpoint()
        _ended(desk, first, "failed", start_failures.CONTEXT_OVERFLOW if pin == "overflowed" else "guest_unreachable")
        second = _main(desk, first, 5)
        desk.hub.clock.advance(1)
        newer = context_object(desk, task, second)
        _ended(desk, second)
        pinned = older if pin != "gone" else str(uuid4())
        scene.ask(task, _main(desk, first, 10), pinned, ("context", older if pin == "complete" else newer, None))


def _refused(scene: _Scene) -> None:
    """Refused for a crossed family (a failure `model_not_allowed`, or a model of the other family), for an overflow
    and after two failed starts from the checkpoint."""
    desk = scene.desk
    for reason, bound in (
        (start_failures.MODEL_NOT_ALLOWED, None),
        (None, ("claude", "deepseek/deepseek-v4.1-flash-1017")),
        (start_failures.CONTEXT_OVERFLOW, None),
    ):
        task, first, checkpoint = scene.with_checkpoint()
        if bound is not None:
            desk.execute("UPDATE hub.session SET bound_family = %s, bound_model_id = %s WHERE id = %s", *bound, first)
        _ended(desk, first, "failed" if reason else "stopped", reason)
        named = start_failures.CONTEXT_OVERFLOW if reason == start_failures.CONTEXT_OVERFLOW else "model_family"
        scene.ask(task, _main(desk, first, 10), None, ("refused", {"object_id": checkpoint, "reason": named}))
    task, first, checkpoint = scene.with_checkpoint()
    _ended(desk, first)
    for failed in (_main(desk, first, 2), _main(desk, first, 4)):
        _ended(desk, failed, "failed", "sandbox_failed")
        _failed_from(desk, task, failed, checkpoint)
    scene.ask(task, _main(desk, first, 10), None, ("refused", {"object_id": checkpoint}))


def _failed_once(scene: _Scene) -> None:
    """One failed start: refused when it was the previous start, also past a start that ran no agent; offered when an
    earlier start failed from it; and two main sessions of one task, for which the failure counts once."""
    desk = scene.desk
    for between in ("none", "no_agent", "worked"):
        task, first, checkpoint = scene.with_checkpoint()
        _ended(desk, first)
        one = _main(desk, first, 2)
        _ended(desk, one, "failed", "agent_start_failed")
        _failed_from(desk, task, one, checkpoint)
        if between != "none":
            other = _main(desk, first, 4)
            if between == "no_agent":
                _ended(desk, other, "failed", CAPACITY_EXHAUSTED, worked=False)
            else:
                _ended(desk, other)
        session = _main(desk, first, 10)
        refused = ("refused", {"object_id": checkpoint})
        scene.ask(task, session, None, ("context", checkpoint, None) if between == "worked" else refused)
        if between == "none":
            # a later main session of the same task: its previous start is `session`, which did not fail from it
            _ended(desk, session)
            scene.ask(task, _main(desk, first, 20), None, ("context", checkpoint, None))


def _scene(desk: Desk) -> _Scene:
    scene = _Scene(desk)
    _offered(scene)
    _refused(scene)
    _failed_once(scene)
    return scene


def test_the_offers_of_every_main_session_are_read_at_once_and_equal_the_single_read(desk: Desk) -> None:
    scene = _scene(desk)
    catalog = desk.hub.config.model_catalog
    with desk.hub.pool.connection() as connection:
        counted = _Counted(connection)
        found = start_failures.offered_many(cast(Any, counted), catalog, scene.mains)
        single = {
            session: start_failures.offered(connection, catalog, task, session, pin)
            for task, session, pin in scene.mains
        }
    assert counted.statements <= MAX_STATEMENTS
    assert found == single
    assert set(found) == set(scene.expected)
    for session, wanted in scene.expected.items():
        checkpoint, refused = found[session]
        if wanted[0] == "context":
            assert refused is None, session
            assert checkpoint is not None, session
            assert (checkpoint["object_id"], checkpoint.get("family")) == wanted[1:], session
        elif wanted[0] == "refused":
            assert (checkpoint, refused) == (None, wanted[1]), session
        else:
            assert (checkpoint, refused) == wanted, session


def test_no_main_session_reads_nothing(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        counted = _Counted(connection)
        assert start_failures.offered_many(cast(Any, counted), desk.hub.config.model_catalog, []) == {}
    assert counted.statements == 0


def test_the_statements_stay_the_same_for_more_main_sessions(desk: Desk) -> None:
    """The number of statements does not grow with the number of main sessions (ADR-1191)."""
    scene = _scene(desk)
    catalog = desk.hub.config.model_catalog
    with desk.hub.pool.connection() as connection:
        few, many = _Counted(connection), _Counted(connection)
        start_failures.offered_many(cast(Any, few), catalog, scene.mains[:3])
        start_failures.offered_many(cast(Any, many), catalog, scene.mains)
    assert many.statements <= MAX_STATEMENTS
    assert few.statements <= many.statements
