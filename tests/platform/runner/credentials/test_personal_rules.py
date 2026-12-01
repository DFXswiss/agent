"""U-RUN-rules: every session start carries the owner's personal rules (ADR-344 section 3, rule E-46).

The amender `rules.personal` opens the owner's `personal_rules` record through the real credential cache against the
hub double: a guest from 0.15.0 gets the text as `harness.personal_rules`, an older one quoted in the context block;
rules that cannot be used start the session without them and log the reason, never the text.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner.rules import session_request
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sessions.records import LocalSession

from .kit import ALICE, Env, kit_env, make_record

Body = Callable[[Env], Awaitable[None]]
RULES = "# Mine\n\n- Answer in German.\n\n## Style\nShort.\n"
CONTEXT = "- Organization: Example (`o`)\n"


def run(dsn: str, body: Body) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env)

    asyncio.run(main())


def local(owner: str | None = ALICE, vm_id: str | None = None) -> LocalSession:
    return LocalSession(
        id="0193000b-0000-7000-8000-000000000001",
        task_id="0193000b-0000-7000-8000-000000000002",
        org_id="0193000b-0000-7000-8000-000000000003",
        wg_id="0193000b-0000-7000-8000-000000000005",
        vm_id=vm_id,
        parent_id=None,
        depth=0,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id=owner,
        created_at=datetime(2026, 11, 30, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def request() -> dict[str, Any]:
    return {"harness": {"context_markdown": CONTEXT}}


async def vm_with_guest(env: Env, guest_version: str) -> str:
    vm = "vm-" + guest_version.replace(".", "").zfill(8)
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES (%s, %s, '1', %s, 'sha256:x', 'ready')",
            (f"g-{guest_version}", f"golden-{guest_version}", guest_version),
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, %s, %s, 'running', 'x', 1, 1024)",
            (vm, vm, f"g-{guest_version}"),
        )
    return vm


def test_the_amender_is_registered() -> None:
    assert "rules.personal" in [amender.name for amender in request_amenders()]
    assert session_request.AMENDERS[0].amend is session_request.amend


def test_a_current_guest_gets_the_rules_verbatim(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "personal_rules")] = make_record({"text": RULES}, kind="personal_rules")
        await env.add_ck()
        found = request()
        await session_request.amend(env.context, local(), found)  # no VM yet: a clone of the current golden
        assert found == {"harness": {"context_markdown": CONTEXT, "personal_rules": RULES}}
        vm = await vm_with_guest(env, "0.15.0")
        again = request()
        await session_request.amend(env.context, local(vm_id=vm), again)
        assert again["harness"]["personal_rules"] == RULES
        assert RULES not in env.log()

    run(store_dsn, body)


def test_an_older_guest_gets_them_quoted_in_the_context_block(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "personal_rules")] = make_record({"text": RULES}, kind="personal_rules")
        await env.add_ck()
        vm = await vm_with_guest(env, "0.14.0")
        found = request()
        await session_request.amend(env.context, local(vm_id=vm), found)
        assert "personal_rules" not in found["harness"]
        assert found["harness"]["context_markdown"].splitlines() == [
            CONTEXT.rstrip("\n"),
            session_request.INTRO,
            "  > # Mine",
            "  >",
            "  > - Answer in German.",
            "  >",
            "  > ## Style",
            "  > Short.",
        ]

    run(store_dsn, body)


def test_rules_that_would_pass_the_context_bound_of_an_older_guest_are_left_out(store_dsn: str) -> None:
    long_rules = "x" + "\n" * (session_request.RULES_MAX_CHARS - 2) + "x"  # blank lines grow to "  >" each
    assert session_request.quoted(CONTEXT, long_rules) is None
    assert session_request.quoted(CONTEXT, "a") is not None

    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "personal_rules")] = make_record({"text": long_rules}, kind="personal_rules")
        await env.add_ck()
        vm = await vm_with_guest(env, "0.14.0")
        found = request()
        await session_request.amend(env.context, local(vm_id=vm), found)
        assert found == request()
        assert "runner.rules too_long session_id=0193000b-0000-7000-8000-000000000001" in env.log()

    run(store_dsn, body)


def test_no_rules_and_no_owner_add_nothing_and_log_nothing(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found = request()
        await session_request.amend(env.context, local(), found)  # the hub has no record: 404
        await session_request.amend(env.context, local(owner=None), found)
        assert found == request()
        assert "runner.rules" not in env.log()
        targets = [r.target for r in env.hub.requests if "/credentials/" in r.target]
        assert targets == [f"/v1/device/credentials/{ALICE}/personal_rules"]

    run(store_dsn, body)


@pytest.mark.parametrize("text", [" \n", "a\x00b", "x" * (session_request.RULES_MAX_CHARS + 1), 7])
def test_a_body_outside_the_contract_is_not_used(store_dsn: str, text: object) -> None:
    async def body(env: Env) -> None:
        env.hub.records[(ALICE, "personal_rules")] = make_record({"text": text}, kind="personal_rules")
        await env.add_ck()
        found = request()
        await session_request.amend(env.context, local(), found)
        assert found == request()
        assert "runner.rules unusable session_id=0193000b-0000-7000-8000-000000000001 reason=body" in env.log()

    run(store_dsn, body)


def test_rules_this_device_cannot_open_or_reach_are_left_out_with_the_reason(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        sid = "session_id=0193000b-0000-7000-8000-000000000001"
        env.hub.records[(ALICE, "personal_rules")] = make_record({"text": RULES}, kind="personal_rules")
        found = request()
        await session_request.amend(env.context, local(), found)  # cached now, but no CK on this device
        assert found == request()
        assert f"runner.rules unusable {sid} reason=key_missing" in env.log()
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        env.hub.get_refusals.append((403, {"error": "forbidden"}))
        await session_request.amend(env.context, local(), found)
        assert f"runner.rules unusable {sid} reason=error error=HubRefusal" in env.log()
        monkeypatch.setattr(session_request, "FETCH_TIMEOUT_S", 0)
        await session_request.amend(env.context, local(), found)
        assert f"runner.rules unusable {sid} reason=timeout" in env.log()
        assert found == request()
        assert RULES not in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("text", "usable"),
    [("a", True), (" a ", True), ("", False), ("\t", False), ("a\x00", False), ("\udfff", False), (None, False)],
)
def test_usable_texts(text: object, usable: bool) -> None:
    assert session_request.usable(text) is usable
