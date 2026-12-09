"""U-RUN-github HOT-52, operations feedback on release 43: the agent and the task overview name the GitHub wait.

After release 43 the runner held operations for the GitHub quota as it should, but the agent saw only `pending`
without text or time and several agents ended their work and reported GitHub as broken; right after the reset 47
operations were rejected with `upstream_error`. Each test here is red on that state: the answer named no reason, a
pre-check that met a GitHub failure of the moment was rejected at once, nothing told the hub, and the branch keeper
asked GitHub at the same moment as the waiting steps.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import psycopg
import pytest

from agent_guest import contract_version
from agent_runner.github import keeper
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations import pipeline as pipeline_module
from agent_runner.subagents import guest_features

from .conftest import REPO, GitHub
from .run10_kit import R10, run10

LIMITED = {"kind": "primary_rate_limit", "reset_in": 600, "times": 1}
FAILING = {"kind": "error", "status": 502, "times": 1}
ROUTE = "GET /repos/{owner}/{repo}"


async def guest_at(r: R10, version: str, changes: tuple[str, ...] = ()) -> None:
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_version = %s, guest_changes = %s", (version, list(changes)))


def test_a_held_operation_tells_the_agent_why_and_until_when(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_at(r, contract_version.version(), (guest_features.WAITING.name,))
        pipeline = r.ok.pipeline
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.held_reason) == ("received", "github_quota")
        # the MCP call is answered at once: pending, why and until when - not a bare pending after 20 s
        told = r.ok.answers()
        assert len(told) == 1
        assert told[0]["status"] == "pending"
        waiting = told[0]["waiting"]
        assert waiting["reason"] == "github_quota"
        assert waiting["until"].endswith("Z")
        assert "Waiting for GitHub quota" in waiting["message"]
        assert "GitHub is not broken" in waiting["message"]
        assert waiting["until"][11:19] in waiting["message"]
        # get_operation says the same
        found = await pipeline.answer(op.id)
        assert found is not None
        assert found["waiting"]["reason"] == "github_quota"
        assert pipeline.github_waiting()
        # a later scan does not answer again
        await pipeline.process(op.id)
        assert len(r.ok.answers()) == 1
        # the reset: the operation goes on and its end comes with operation.finished
        github.clock.now += 601
        pipeline._quota_until[op.id] = ("github_quota", 0.0, sid)
        await pipeline.process(op.id)
        op = await r.ok.op(op.id)
        assert op.state == "succeeded", op.answer
        assert op.id in r.ok.notified
        assert not pipeline.github_waiting()
        found = await pipeline.answer(op.id)
        assert found is not None
        assert "waiting" not in found

    run10(store_dsn, github, tmp_path, body)


def test_an_early_answer_the_guest_does_not_take_is_logged(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    """The early answer only informs: a guest that does not take it leaves the operation held, and the final answer
    still comes with `operation.finished`."""

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_at(r, contract_version.version(), (guest_features.WAITING.name,))
        r.guest.answer_errors.append(GuestUnreachable("answer_pending"))
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.held_reason) == ("received", "github_quota")
        assert any(f"waiting_answer_failed operation_id={op.id} error=" in line for line in r.ok.lines)
        assert not any(f"waiting_answered operation_id={op.id}" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body)


def test_a_session_whose_vm_is_gone_gets_no_early_answer(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    """The operation stays held while its VM was removed (the session ended meanwhile): nobody is left to answer."""

    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_at(r, "0.32.0")  # not told on the first hold
        github.faults({"route": ROUTE, "kind": "primary_rate_limit", "reset_in": 600, "times": 2})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        await guest_at(r, contract_version.version(), (guest_features.WAITING.name,))
        async with r.ok.env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.vm WHERE id = %s", (op.vm_id,))
        pipeline = r.ok.pipeline
        pipeline._quota_until[op.id] = ("github_quota", 0.0, sid)
        await pipeline.process(op.id)
        assert (await r.ok.op(op.id)).held_reason == "github_quota"
        assert r.ok.answers() == []

    run10(store_dsn, github, tmp_path, body)


def test_a_failing_report_of_the_wait_never_ends_the_operation(
    store_dsn: str, github: GitHub, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the executor waits for GitHub's quota the report of the wait only informs: a store that fails it is a
    log line, and the operation goes on after the reset."""

    async def body(r: R10) -> None:
        sid = await r.session()
        r.ok.env.clock.on_sleep = lambda seconds: setattr(github.clock, "now", github.clock.now + seconds)

        async def unavailable(_session_id: str) -> None:
            raise psycopg.OperationalError("the store is away")

        monkeypatch.setattr(r.ok.pipeline, "_report_wait", unavailable)
        github.faults({"route": "GET /repos/{owner}/{repo}/tarball/{ref}", **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.state == "succeeded", op.answer
        failed = [line for line in r.ok.lines if f"wait_report_failed operation_id={op.id}" in line]
        assert [line.rsplit(" ", 1)[1] for line in failed] == ["error=OperationalError"] * 2

    run10(store_dsn, github, tmp_path, body)


def test_an_older_guest_gets_no_early_answer(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        await guest_at(r, "0.32.0")
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        assert r.ok.answers() == []  # its contracts know no `waiting`: it answers `pending` after 20 s itself
        found = await r.ok.pipeline.answer(op.id)
        assert found is not None
        assert guest_features.without_waiting(found) == {"operation_id": op.id, "status": "pending"}

    run10(store_dsn, github, tmp_path, body)


def test_a_check_that_meets_a_github_failure_waits_instead_of_failing(
    store_dsn: str, github: GitHub, tmp_path: Any
) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        pipeline = r.ok.pipeline
        github.faults({"route": ROUTE, **FAILING})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (op.state, op.held_reason, op.answer) == ("received", "github_unavailable", None)
        assert any(f"held operation_id={op.id} reason=github_unavailable" in line for line in r.ok.lines)
        assert not any(f"waiting operation_id={op.id}" in line for line in r.ok.lines)  # nobody is asked
        found = await pipeline.answer(op.id)
        assert found is not None
        assert found["waiting"]["reason"] == "github_unavailable"
        reason, resume, _session = pipeline._quota_until[op.id]
        assert resume == pipeline.env.wall() + pipeline_module.UNAVAILABLE_RECHECK_S
        await pipeline.process(op.id)  # before the next check: no request
        assert (await r.ok.op(op.id)).state == "received"
        pipeline._quota_until[op.id] = (reason, 0.0, sid)
        await pipeline.process(op.id)
        op = await r.ok.op(op.id)
        assert op.state == "succeeded", op.answer

    run10(store_dsn, github, tmp_path, body)


def test_a_wait_for_github_is_reported_to_a_hub_that_takes_it(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        pipeline = r.ok.pipeline
        pipeline.env.desired = {"model_fallback": {"api": pipeline_module.GITHUB_WAIT_API}}
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        waits = [item for kind, item in await r.ok.outbox() if kind == "session_wait"]
        assert len(waits) == 1
        assert waits[0]["session_id"] == sid
        assert waits[0]["cause"] == "github_quota"
        assert waits[0]["dfx_choice"] is False
        assert waits[0]["wait_until"] is not None
        await pipeline.process(op.id)  # unchanged: nothing new
        assert len([kind for kind, _ in await r.ok.outbox() if kind == "session_wait"]) == 1
        github.clock.now += 601
        pipeline._quota_until[op.id] = ("github_quota", 0.0, sid)
        await pipeline.process(op.id)
        waits = [item for kind, item in await r.ok.outbox() if kind == "session_wait"]
        assert [item["wait_until"] for item in waits][-1] is None  # the wait ended

    run10(store_dsn, github, tmp_path, body)


def test_no_report_to_an_older_hub(store_dsn: str, github: GitHub, tmp_path: Any) -> None:
    async def body(r: R10) -> None:
        sid = await r.session()
        r.ok.pipeline.env.desired = {"model_fallback": {"api": 2}}
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        assert [kind for kind, _ in await r.ok.outbox() if kind == "session_wait"] == []

    run10(store_dsn, github, tmp_path, body)


def test_a_failed_pre_check_names_what_failed() -> None:
    """HOT-52, from operations: a merge commit was refused after eleven minutes with only "A pre-check of the operation
    failed."; the answer now says whether GitHub refused a request (its kind and status) or the platform failed."""
    from agent_runner.github.client import GitHubError  # noqa: PLC0415

    github = pipeline_module.precheck_message(GitHubError("unprocessable", status=422, message="secret text"))
    assert "GitHub answered unprocessable, HTTP 422" in github
    assert "secret text" not in github  # GitHub's text is never passed on
    assert "(TimeoutError)" in pipeline_module.precheck_message(TimeoutError())
    assert pipeline_module._detail(GitHubError("forbidden", status=403)) == " kind=forbidden status=403"
    assert pipeline_module._detail(ValueError()) == ""


def test_the_keeper_waits_while_operations_wait_for_github(monkeypatch: pytest.MonkeyPatch) -> None:
    class Pipeline:
        waiting = True

        def github_waiting(self) -> bool:
            return self.waiting

    context: Any = type("Context", (), {})()
    assert not keeper._github_waiting(context)  # no pipeline
    found = Pipeline()
    monkeypatch.setattr(pipeline_module, "existing", lambda _context: found)
    assert keeper._github_waiting(context)
    found.waiting = False
    assert not keeper._github_waiting(context)
    # `keep` itself skips the candidate before it reads anything (no session, no client: an empty environment)
    found.waiting = True
    deliverer: Any = type("Deliverer", (), {"env": type("Env", (), {"context": context})()})()
    with pytest.raises(keeper.Skip) as skipped:
        asyncio.run(keeper.keep(deliverer, keeper.Candidate("s", REPO, 1)))
    assert str(skipped.value) == "github_waiting"


def test_a_keeper_round_skips_while_operations_wait_for_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """`keeper.keep` asks nothing - not even the store - while the pipeline's operations wait for GitHub."""
    monkeypatch.setattr(keeper, "_github_waiting", lambda _context: True)
    deliverer: Any = type("Deliverer", (), {"env": type("Env", (), {"context": object()})()})()
    with pytest.raises(keeper.Skip) as skipped:
        asyncio.run(keeper.keep(deliverer, cast(Any, None)))
    assert str(skipped.value) == "github_waiting"


def test_a_wait_of_an_operation_whose_session_is_gone_holds_nothing(
    store_dsn: str, github: GitHub, tmp_path: Any
) -> None:
    """Review 1 of the merge of develop: an operation held for GitHub whose session the device no longer knows is
    refused (`not_found`) and waits for GitHub no more, so the branch keeper does not skip its rounds until a
    restart."""

    async def body(r: R10) -> None:
        sid = await r.session()
        pipeline = r.ok.pipeline
        github.faults({"route": ROUTE, **LIMITED})
        op = await r.run(sid, "github.checkout", {"repo": REPO})
        assert op.held_reason == "github_quota"
        assert pipeline.github_waiting()

        async def unknown(_op: Any) -> None:
            return None

        setattr(pipeline, "_session", unknown)  # noqa: B010 - the device no longer knows the session
        await pipeline.process(op.id)
        assert not pipeline.github_waiting()

    run10(store_dsn, github, tmp_path, body)
