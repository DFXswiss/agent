"""U-RUN-model (ADR-775 section 3 as amended on 2026-12-23, KONZEPT E-73, ADR-818): production logs stay with the
permitted provider families (`provision.LOG_PROVIDERS`: the first and the second program's families).

The hub decides the model access of every session and orders no access outside them for a task that has read
production logs (`agent_hub.models.access`, `walk` with `logs`). The runner chooses nothing, but its own check of an
order (`model.ordered.outside`) refuses a start or resume on DFX access (`platform`) for such a task as well:

- **the task read the logs**: the hub's mark `logs_read` of the desired state (it outlives the task's close, the wipe of
  a closed task and a move to another device), or a `loki.query` of the task executing or succeeded on this device
  (`loki.reads.task_read`, before the hub's next desired state) - the order is refused with `logs_read`, reported as
  `access_refused`, and nothing is provisioned; an access of a permitted family is never affected;
- **unaffected**: a query of another task, one that ended `failed`, or an operation of another type;
- a renewal of a running session (`start` false) is no start outside: it is not checked again.

Real starts against the fake guest over the credential hub and a real store."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest

from agent_runner.model import access, ordered, orders, policy
from agent_runner.model.access import AccessRefused
from agent_runner.taskwipe import wipe

from ..sessions.kit import TASK, WG, desired, session_id
from .fallback_kit import FKit, fallback_kit, listed, on_platform, order, state
from .kit import model_env
from .test_operator import pool_dir

OTHER_TASK = "01930004-0000-7000-8000-000000000002"


def case(store_dsn: str, tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env, pool_dir(tmp_path)) as found:
            await body(found)

    asyncio.run(main())


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused start does not wait for the hub's next order."""
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)
    monkeypatch.setattr(ordered, "POLL_S", 0.0)


async def queried(pool: Any, *, task_id: str = TASK, op_state: str = "succeeded", op_type: str = "loki.query") -> str:
    """A `loki.query` (or another type) of a session of the task, in `op_state`, as the pipeline records it."""
    op_id = str(uuid.uuid4())
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params)"
            " VALUES (%s, %s, %s, %s, %s, %s, '{}')",
            (op_id, session_id(1), task_id, WG, op_type, op_state),
        )
    return op_id


def given(found: FKit, n: int, ordered_access: dict[str, Any], *, marked: bool = False) -> Any:
    """The hub orders `ordered_access` for session `n`; `marked`: its entry carries the hub's mark `logs_read`."""
    item = {**listed(n, ordered_access), **({"logs_read": True} if marked else {})}
    found.set_desired(state(item))
    return desired(n, access=orders.parse(ordered_access))


async def refused_with_logs(found: FKit, wanted: Any) -> None:
    """The start of `wanted` on its DFX order is refused by the check: reported as `logs_read`, nothing provisioned."""
    before = len(found.credentials())
    with pytest.raises(AccessRefused) as refused:
        await ordered.resolve(found.kit.session_env, wanted)
    assert refused.value.reason == access.UNAVAILABLE  # no next order came: the session gets no access
    reported = await found.kit.of_kind("access_refused")
    assert reported[-1] == {"session_id": wanted.session_id, "seq": wanted.access.seq, "reason": orders.LOGS_READ}
    assert len(found.credentials()) == before


UNAFFECTED = [
    pytest.param(None, id="no-query"),
    pytest.param({"task_id": OTHER_TASK}, id="other-task"),
    pytest.param({"op_state": "failed"}, id="failed-query"),
    pytest.param({"op_type": "dfx.debug"}, id="other-type"),
]


@pytest.mark.parametrize("query", UNAFFECTED)
def test_a_dfx_order_is_carried_out_while_the_task_read_no_logs(
    store_dsn: str, tmp_path: Path, query: dict[str, str] | None
) -> None:
    async def body(found: FKit) -> None:
        if query is not None:
            await queried(found.env.pool, **query)
        resolved = await ordered.resolve(found.kit.session_env, given(found, 2, on_platform()))
        assert resolved.label == "platform"
        assert await found.kit.of_kind("access_refused") == []

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("op_state", ["succeeded", "executing"])
def test_a_dfx_order_of_a_task_whose_query_ran_here_is_refused(store_dsn: str, tmp_path: Path, op_state: str) -> None:
    """A query that executes counts as well (`succeeded` is written only after it returned); a query that ended
    `failed` reached no transcript, and the platform access is allowed again."""

    async def body(found: FKit) -> None:
        op_id = await queried(found.env.pool, op_state=op_state)
        await refused_with_logs(found, given(found, 2, on_platform()))
        assert f"order_refused session_id={session_id(2)} seq=1 reason=logs_read" in found.log()
        # an order of a permitted family of the same task is never affected
        own = await ordered.resolve(found.kit.session_env, given(found, 3, order()))
        assert own.label == "subscription"
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.operation SET state = 'failed' WHERE id = %s", (op_id,))
        assert (await ordered.resolve(found.kit.session_env, given(found, 4, on_platform()))).label == "platform"

    case(store_dsn, tmp_path, body)


def test_the_hubs_mark_keeps_a_wiped_or_moved_task_off_the_platform(store_dsn: str, tmp_path: Path) -> None:
    """Read logs -> the task is closed and the wipe deletes every row of it (`taskwipe.wipe`, ADR-776: the `loki.query`
    row among them) -> it is prompted again here or continues on another device: only the hub's `logs_read` is left,
    and the check refuses every start outside the permitted families with it, of a main session and of a subagent."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        await queried(found.env.pool)
        assert await access.logs_read(env, desired(3))
        async with found.env.pool.connection() as conn, conn.transaction():
            ids = await wipe.collect(conn, TASK)
            assert await wipe.delete_rows(conn, ids.all, TASK) > 0
        assert not await access.logs_read(env, desired(3))  # the device's own mark went with the wipe
        # without the hub's mark (the gap it closes) the platform access would serve it
        assert (await ordered.resolve(env, given(found, 3, on_platform()))).label == "platform"
        await refused_with_logs(found, given(found, 4, on_platform(), marked=True))
        child = given(found, 5, on_platform(2), marked=True)
        await refused_with_logs(found, desired(5, depth=1, parent_session_id=session_id(4), access=child.access))
        assert (await ordered.resolve(env, given(found, 6, order(), marked=True))).label == "subscription"

    case(store_dsn, tmp_path, body)


def test_a_renewal_of_a_running_session_is_not_checked_again(store_dsn: str, tmp_path: Path) -> None:
    """The check holds for a start or resume outside the permitted families (`ordered.provide` with `start`); the
    renewal of the
    credential of a session that already runs there (`start` false) changes nothing of where it runs."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        await queried(found.env.pool)
        wanted = given(found, 2, on_platform())
        renewed = await ordered.provide(env, wanted, orders.parse(on_platform()), start=False)
        assert renewed.label == "platform"
        with pytest.raises(ordered.Refused) as refused:
            await ordered.provide(env, wanted, orders.parse(on_platform()))
        assert refused.value.reason == orders.LOGS_READ

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    ("sessions", "read"),
    [
        pytest.param([], False, id="none"),
        pytest.param([{"task_id": TASK, "logs_read": False}], False, id="false"),
        pytest.param([{"task_id": TASK, "logs_read": "yes"}], False, id="malformed"),
        pytest.param([{"task_id": OTHER_TASK, "logs_read": True}], False, id="other-task"),
        pytest.param(["junk", {"task_id": TASK, "logs_read": True}], True, id="marked"),
        pytest.param("junk", False, id="not-a-list"),
    ],
)
def test_the_hubs_mark_of_a_task(sessions: Any, *, read: bool) -> None:
    assert policy.logs_read({"sessions": sessions}, TASK) is read
    assert policy.logs_read(None, TASK) is False


def test_which_kinds_may_run_after_a_production_log_read() -> None:
    """The owner's decision of 2026-12-23: the first and the second program's families alike, each on its own kinds;
    DFX access and every other or unknown family stay outside (fail closed)."""
    kinds = ("subscription", "api_key", access.OPERATOR, "platform")
    permitted = ["subscription", "api_key", access.OPERATOR]
    assert [kind for kind in kinds if access.logs_permitted(kind, "claude")] == permitted
    assert [kind for kind in kinds if access.logs_permitted(kind, "openai")] == permitted
    for family in ("openrouter", "google", "unknown", None):
        assert [kind for kind in kinds if access.logs_permitted(kind, family)] == [], family


def test_without_a_daemon_context_only_the_hubs_mark_counts() -> None:
    env = type("Env", (), {"desired": state({"task_id": TASK, "logs_read": True}), "context": None})()
    assert asyncio.run(access.logs_read(env, desired(1)))
    env.desired = state()
    assert not asyncio.run(access.logs_read(env, desired(1)))
