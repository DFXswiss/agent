"""U-RUN-contexts: registration at the extension points, the daemon task, the production environment, the
pull-request links and the settings (ADR-072 sections 4, 6 and 8)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry
from agent_runner.ci.bounds import LINK_WAIT_S
from agent_runner.config import load_config
from agent_runner.contexts import involvement, prlinks, session_request, store, tasks
from agent_runner.contexts.env import ContextEnv, contexts_for, existing
from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.operations import creations
from agent_runner.sessions.extensions import request_amenders, state_observers
from agent_runner.sync.http import HubRefusal
from tests.platform.runner import decided

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import KEY, NOW, TASK, WG, session_id
from .kit import ckit, transport_error
from .test_checkpoint import objects


def test_the_area_is_registered_at_its_extension_points() -> None:
    from agent_runner.vm.extensions import retire_hooks  # noqa: PLC0415

    assert "contexts.checkpoint" in [hook.name for hook in retire_hooks()]
    assert "contexts" in [task.name for task in registry.tasks()]
    assert "contexts.checkpoint" in [observer.name for observer in state_observers()]
    assert "contexts.restore" in [amender.name for amender in request_amenders()]


def test_the_settings_have_generous_defaults_and_bounds(tmp_path: Path) -> None:
    """The interval and the limits of a checkpoint are the hub's decisions (`context`, ADR-820); only the size cap of
    the local cache, a bound of the device's own disk, stays a setting."""
    config = load_config({}, platform="darwin", require=frozenset(), expand_user=lambda _p: str(tmp_path))
    assert (config.context_interval_seconds, config.context_cache_mib) == (600, 20_480)
    assert (config.context_workspace_mib, config.context_transcript_mib) == (4096, 4096)
    assert config.context_wait_seconds == 180
    assert config.contexts_dir == config.home / "contexts"
    decided.install({"context.interval_s": 60})
    custom = load_config(
        {"AGENT_RUNNER_CONTEXT_INTERVAL_SECONDS": "5", "AGENT_RUNNER_CONTEXT_CACHE_MIB": "0"},
        platform="darwin",
        require=frozenset(),
        expand_user=lambda _p: str(tmp_path),
    )
    assert (custom.context_interval_seconds, custom.context_cache_mib, custom.moved) == (
        60,
        0,
        ("CONTEXT_INTERVAL_SECONDS",),
    )
    from agent_runner.config import environment  # noqa: PLC0415
    from agent_runner.errors import RunnerError  # noqa: PLC0415

    assert "AGENT_RUNNER_CONTEXT_INTERVAL_SECONDS" not in environment(custom)
    assert environment(custom)["AGENT_RUNNER_CONTEXT_CACHE_MIB"] == "0"
    with pytest.raises(RunnerError):
        load_config({"AGENT_RUNNER_CONTEXT_CACHE_MIB": "x"}, platform="darwin", require=frozenset())


class Manager:
    on_unreachable: Any = None

    async def wait_reconciled(self) -> None:
        return None


def test_contexts_for_builds_one_environment_from_the_daemon(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        context = env.context
        key_file = tmp_path / "key"
        key_file.write_text(KEY)
        key_file.chmod(0o600)
        config = load_config({}, platform="darwin", require=frozenset(), expand_user=lambda _p: str(tmp_path))
        context.config = SimpleNamespace(
            platform_root_key=context.config.platform_root_key,
            model_catalog=None,
            openrouter_key_file=key_file,
            model_upstream_openrouter="https://openrouter.ai/api",
            session_idle_seconds=120,
            contexts_dir=config.contexts_dir,
            tmp_dir=config.tmp_dir,
            context_interval_seconds=300,
            context_cache_mib=1,
            context_workspace_mib=2,
            context_transcript_mib=3,
            context_wait_seconds=7,
        )
        context._vm_manager = Manager()
        assert existing(context) is None
        built = contexts_for(context)
        assert isinstance(built, ContextEnv)
        assert contexts_for(context) is built
        assert existing(context) is built
        assert (built.interval_s, built.cache_bytes, built.workspace_bytes) == (300.0, 1 << 20, 2 << 20)
        assert built.transcript_bytes == 3 << 20
        assert built.wait_s == 7.0
        assert built.session_lock("a") is built.session_lock("a")
        assert built.cache.root == config.contexts_dir
        assert contexts_for(SimpleNamespace(identity=None)) is None
        # the amender without an enrolled device changes nothing
        found: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(SimpleNamespace(identity=None), None, found)  # type: ignore[arg-type]
        assert found == {"harness": {"context_markdown": "x"}}
        # the task ends at once without an enrolled device
        bare = SimpleNamespace(identity=None, log=context.log)
        await tasks.run_contexts(bare)
        assert "runner.contexts not_enrolled" in env.log()

    run(rig, body)


def test_the_task_runs_rounds_until_stopped_and_survives_a_failing_round(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        from .kit import archive  # noqa: PLC0415

        ck.guest.archives[sid] = archive()
        async with env.pool.connection() as conn:
            await store.mark_due(
                conn, session_id=sid, task_id=TASK, org_id=str(ck.pk.kit.guest.org_id), wg_id=WG, at=ck.contexts.now()
            )
        stopping = asyncio.Event()
        rounds = 0
        original = prlinks.round

        async def counted(found: ContextEnv) -> int:
            nonlocal rounds
            rounds += 1
            if rounds == 1:
                ck.contexts.wake.set()  # a due checkpoint: the next round starts at once
                raise RuntimeError("boom")
            stopping.set()
            return await original(found)

        prlinks_round = prlinks.round
        setattr(prlinks, "round", counted)  # noqa: B010
        try:
            env.context.stopping = stopping
            await asyncio.wait_for(tasks.run_contexts(env.context), 5)
        finally:
            setattr(prlinks, "round", prlinks_round)  # noqa: B010
        assert rounds == 2
        assert any("round_failed error=RuntimeError" in line for line in ck.lines)
        assert ck.contexts.cache.root.is_dir()
        assert len(await objects(ck)) == 1  # exported by the first loop; the upload loop runs beside it

    run(rig, body)


async def succeeded_pull(
    env: Any,
    n: int = 1,
    *,
    repo: str = "Owner/Repo",
    number: object = 7,
    existing: bool = False,
    age_s: float | None = None,
    pull_id: int = 1,
) -> str:
    """A succeeded `github.create_pull_request` operation of session 1 (`existing`: it adopted an open one), finished
    `age_s` seconds ago (an adoption: past `store.ADOPTED_WAIT_S` unless given); `pull_id` GitHub's ID of the pull
    request (`result.id`)."""
    op_id = f"01930007-0000-7000-8000-{n:012d}"
    from psycopg.types.json import Jsonb  # noqa: PLC0415

    from ..sessions.kit import ORG  # noqa: PLC0415

    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result)"
            " VALUES (%s, %s, %s, %s, %s, 'github.create_pull_request', 'succeeded', %s, %s)",
            (
                op_id,
                session_id(1),
                TASK,
                WG,
                ORG,
                Jsonb({"repo": repo, "head": "a", "base": "b", "title": "t"}),
                Jsonb(
                    {"number": number, "url": "https://example.com/pr", "id": pull_id, "draft": True}
                    | ({"existing": True} if existing else {})
                ),
            ),
        )
        age = age_s if age_s is not None else (store.ADOPTED_WAIT_S + 60.0 if existing else 0.0)
        await conn.execute(  # the sessions' wall clock of the kit (`ContextEnv.now`)
            "UPDATE runner.operation SET updated_at = %s WHERE id = %s", (NOW - timedelta(seconds=age), op_id)
        )
    return op_id


def test_links_registered_before_ci_02_are_registered_again_once(rig: Rig) -> None:
    """Migration `0070_adopted_pr_links`: a done registration of an adopted pull request goes back to `pending` once,
    so the round seals it again as adopted (the hub replaces the body); other registrations stay done."""
    from pathlib import Path  # noqa: PLC0415

    from agent_runner import store as runner_store  # noqa: PLC0415

    migration = Path(runner_store.__file__).parent / "migrations" / "0070_adopted_pr_links.sql"

    async def body(env: Any) -> None:
        ck = await ckit(env)
        adopted = await succeeded_pull(env, existing=True)
        created = await succeeded_pull(env, 2, number=8)
        own = await succeeded_pull(env, 3, number=8, existing=True)  # S found its own pull request 8: no adoption
        async with env.pool.connection() as conn:
            for op_id in (adopted, created, own):
                await conn.execute(
                    "INSERT INTO runner.context_pr_link (operation_id, state, epoch, tag) VALUES (%s, 'done', 1, 't')",
                    (op_id,),
                )
        assert await prlinks.round(ck.contexts) == 0  # registered before the update: nothing due
        async with env.pool.connection() as conn:
            await conn.execute(migration.read_text(encoding="utf-8"))
            cur = await conn.execute("SELECT state FROM runner.context_pr_link WHERE operation_id = %s", (own,))
            assert await cur.fetchone() == ("done",)  # its link stays sealed as created
        assert await prlinks.round(ck.contexts) == 1
        [link] = ck.store.links
        wk = scope_key("wg", WG, 1)
        binding = {"wg_id": WG, "epoch": 1, "tag": link["tag"], "task_id": TASK, "origin": f"device:{session_id(1)}"}
        opened = crypto.open_pr_link_body(
            crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=link["sealed"]
        )
        assert opened == ("Owner/Repo", 7, True)
        assert await prlinks.round(ck.contexts) == 0  # once

    run(rig, body)


def test_an_adopted_pull_request_is_registered_as_adopted(rig: Rig) -> None:
    """CI-02: the task still learns the link of a pull request its session found open already, but the sealed body
    says adopted, so no reader takes the session for its creator (D-12)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await succeeded_pull(env, existing=True)
        await succeeded_pull(env, 2, number=8)
        assert await prlinks.round(ck.contexts) == 2
        wk = scope_key("wg", WG, 1)
        opened = []
        for link in ck.store.links:
            binding = {
                "wg_id": WG,
                "epoch": 1,
                "tag": link["tag"],
                "task_id": TASK,
                "origin": f"device:{session_id(1)}",
            }
            opened.append(
                crypto.open_pr_link_body(
                    crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=link["sealed"]
                )
            )
        assert sorted(opened) == [("Owner/Repo", 7, True), ("Owner/Repo", 8, False)]

    run(rig, body)


def test_pull_requests_are_registered_once_as_opaque_tags(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env)
        await succeeded_pull(env, 2, number="seven")  # not a number: never registered
        assert await prlinks.round(ck.contexts) == 1
        [link] = ck.store.links
        wk = scope_key("wg", WG, 1)
        tag = crypto.pr_link_tag(crypto.pr_link_key(wk), "owner/repo", 7)
        assert {key: value for key, value in link.items() if key != "sealed"} == {
            "session_id": session_id(1),
            "epoch": 1,
            "tag": tag,
        }
        # the sealed body names the pull request for a reader with WK, bound to the task and this device's session
        binding: dict[str, Any] = {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag,
            "task_id": TASK,
            "origin": f"device:{session_id(1)}",
        }
        opened = crypto.open_pr_link(
            crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=link["sealed"]
        )
        assert opened == ("Owner/Repo", 7)  # as GitHub spells it; the tag is over the lower-case name
        assert await prlinks.round(ck.contexts) == 0  # done: never again
        assert any(f"pr_link_registered operation_id={op_id}" in line for line in ck.lines)

    run(rig, body)


def test_an_adopted_registration_is_done_only_once_the_hub_keeps_it_adopted(rig: Rig) -> None:
    """A runner updated before the hub: the old hub answers the re-registration `replayed` but keeps the body sealed
    as created and has no device read route, so the registration stays due with backoff; once the hub is updated
    the replay replaces the body, the read confirms it and the registration is done."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.before_ci_02 = True
        op_id = await succeeded_pull(env, existing=True)
        wk = scope_key("wg", WG, 1)
        tag = crypto.pr_link_tag(crypto.pr_link_key(wk), "owner/repo", 7)
        binding: dict[str, Any] = {
            "wg_id": WG,
            "epoch": 1,
            "tag": tag,
            "task_id": TASK,
            "origin": f"device:{session_id(1)}",
        }
        created = crypto.seal_pr_link(crypto.pr_link_body_key(wk), **binding, repo="Owner/Repo", number=7)
        ck.store.stored[(1, tag)] = {"session_id": session_id(1), "epoch": 1, "tag": tag, "sealed": created}
        assert await prlinks.round(ck.contexts) == 1
        assert ck.store.stored[(1, tag)]["sealed"] == created  # the old hub kept the old body
        assert any(f"pr_link_retry operation_id={op_id} adopted_unconfirmed" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            cur = await conn.execute("SELECT state FROM runner.context_pr_link WHERE operation_id = %s", (op_id,))
            assert await cur.fetchone() == ("pending",)
            await conn.execute("UPDATE runner.context_pr_link SET next_at = NULL")
        ck.store.before_ci_02 = False  # the hub is updated
        ck.store.stored[(1, tag)]["sealed"] = None  # a body that does not open is no confirmation either
        ck.store.links.clear()
        original = ck.store._link

        def keep(body: Any) -> Any:  # this replay is not stored: the read finds the unopenable body
            ck.store.links.append(body)
            return 200, {"replayed": True}

        ck.store._link = keep  # type: ignore[method-assign]
        assert await prlinks.round(ck.contexts) == 1
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_pr_link SET next_at = NULL")
        ck.store._link = original  # type: ignore[method-assign]
        assert await prlinks.round(ck.contexts) == 1
        opened = crypto.open_pr_link_body(
            crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=ck.store.stored[(1, tag)]["sealed"]
        )
        assert opened == ("Owner/Repo", 7, True)
        assert any(f"pr_link_registered operation_id={op_id}" in line for line in ck.lines)
        assert await prlinks.round(ck.contexts) == 0
        assert sum("adopted_unconfirmed" in line for line in ck.lines) == 2

    run(rig, body)


def test_a_session_that_adopts_its_own_pull_request_keeps_its_link_created(rig: Rig) -> None:
    """D-12: session S created the pull request and later asks for it once more (`existing`). That is no adoption:
    the operation is settled done without a registration, the link stays sealed as created, and the CI area of another
    device still finds S as the creator."""
    from agent_runner.ci.area import Owner  # noqa: PLC0415
    from agent_runner.ci.links import HubPulls  # noqa: PLC0415

    from ..sessions.kit import ORG  # noqa: PLC0415

    class Book:
        def assignments(self) -> list[tuple[str, str]]:
            return [(ORG, WG)]

    async def body(env: Any) -> None:
        ck = await ckit(env)
        await succeeded_pull(env)  # S creates pull request 7
        assert await prlinks.round(ck.contexts) == 1
        [created] = ck.store.links
        again = await succeeded_pull(env, 2, repo="OWNER/repo", existing=True)  # S finds its own pull request open
        assert await prlinks.round(ck.contexts) == 0
        assert ck.store.links == [created]  # nothing registered, nothing resealed
        assert any("pr_link_own_adoptions_settled count=1" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT state, epoch, tag FROM runner.context_pr_link WHERE operation_id = %s", (again,)
            )
            assert await cur.fetchone() == ("done", 1, created["tag"])
        wk = scope_key("wg", WG, 1)
        binding = {"wg_id": WG, "epoch": 1, "tag": created["tag"], "task_id": TASK, "origin": f"device:{session_id(1)}"}
        stored = ck.store.stored[(1, created["tag"])]["sealed"]
        assert (
            crypto.open_pr_link_body(crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=stored)[2]
            is False
        )
        pulls = HubPulls(ck.contexts.hub, ck.contexts.db, ck.contexts.sessions.storage_key, Book(), ck.lines.append)
        assert await pulls.find("Owner/Repo", 7, ORG) == Owner(ORG, WG, TASK, session_id(1))
        assert await prlinks.round(ck.contexts) == 0  # settled once

    run(rig, body)


def test_a_session_that_adopts_a_new_pull_request_of_its_old_number_adopts_it(rig: Rig) -> None:
    """Finding C of the review of #4532, red at develop 7e0b2964: session S created #7 (ID 1001) of a repository, which
    was made anew under the same name; S then finds the new #7 (ID 2001) open. Name and number alone took it for S's
    own creation found again: settled without a registration, and its involvement skipped as `own_creation`, so the
    link stayed sealed as created and no row said adopted. Now the IDs decide where both name one: the new #7 is
    registered and sealed as adopted and its involvement is `adopted`; the old one found again (equal IDs) stays
    settled as before."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        made = await succeeded_pull(env, pull_id=1001)  # S creates #7 of Owner/Repo
        kept = await succeeded_pull(env, 2, repo="Owner/Kept", pull_id=1001)  # and #7 of Owner/Kept
        assert await prlinks.round(ck.contexts) == 2
        again = await succeeded_pull(env, 3, repo="owner/kept", existing=True, pull_id=1001)  # the same one again
        adopted = await succeeded_pull(env, 4, existing=True, pull_id=2001)  # the new #7 of the remade Owner/Repo
        assert await prlinks.round(ck.contexts) == 1
        assert any("pr_link_own_adoptions_settled count=1" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT operation_id::text, state FROM runner.context_pr_link WHERE operation_id = ANY(%s::uuid[])",
                ([again, adopted],),
            )
            assert dict(await cur.fetchall()) == {again: "done", adopted: "done"}
        wk = scope_key("wg", WG, 1)
        tag = crypto.pr_link_tag(crypto.pr_link_key(wk), "owner/repo", 7)
        origin = f"device:{session_id(1)}"
        binding: dict[str, Any] = {"wg_id": WG, "epoch": 1, "tag": tag, "task_id": TASK, "origin": origin}
        stored = ck.store.stored[(1, tag)]["sealed"]
        opened = crypto.open_pr_link_body(crypto.pr_link_body_key(wk), crypto.pr_link_key(wk), **binding, sealed=stored)
        assert opened == ("Owner/Repo", 7, True)  # sealed as adopted now
        assert await involvement.round(ck.contexts) == 4
        submitted = {key: sent["role"] for key, sent in ck.store.involved.items()}
        assert submitted == {made: "created", kept: "created", adopted: "adopted"}
        assert any(f"pr_involvement_skipped reason=own_creation operation_id={again}" in line for line in ck.lines)

    run(rig, body)


def test_an_adopted_registration_of_a_link_another_session_holds_is_settled(rig: Rig) -> None:
    """Session A of the task created the pull request (its link is sealed as created); session B of the same task
    adopts it later. The hub keeps A's body (only the registering session reseals), so B's registration is done with
    the epoch and tag at once - not retried - and A's body stays."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        wk = scope_key("wg", WG, 1)
        tag = crypto.pr_link_tag(crypto.pr_link_key(wk), "owner/repo", 7)
        creator = session_id(2)
        created = crypto.seal_pr_link(
            crypto.pr_link_body_key(wk),
            wg_id=WG,
            epoch=1,
            tag=tag,
            task_id=TASK,
            origin=f"device:{creator}",
            repo="Owner/Repo",
            number=7,
        )
        ck.store.stored[(1, tag)] = {"session_id": creator, "epoch": 1, "tag": tag, "sealed": created}
        op_id = await succeeded_pull(env, existing=True)  # session 1 adopts it
        assert await prlinks.round(ck.contexts) == 1
        assert ck.store.stored[(1, tag)] == {"session_id": creator, "epoch": 1, "tag": tag, "sealed": created}
        assert any(f"pr_link_registered operation_id={op_id}" in line for line in ck.lines)
        assert not any("adopted_unconfirmed" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT state, epoch, tag FROM runner.context_pr_link WHERE operation_id = %s", (op_id,)
            )
            assert await cur.fetchone() == ("done", 1, tag)
        assert await prlinks.round(ck.contexts) == 0

    run(rig, body)


def test_an_adoption_waits_so_a_late_creator_keeps_its_link(rig: Rig) -> None:
    """Session B of the task adopts the pull request before the registration of its creator A arrives (A's device was
    cut off from the hub). B registers only `ADOPTED_WAIT_S` after its operation, so the hub takes A's link first, B's
    registration finds it and is settled, and the CI area finds A as the creator."""
    from agent_runner.ci.area import Owner  # noqa: PLC0415
    from agent_runner.ci.links import HubPulls  # noqa: PLC0415

    from ..sessions.kit import ORG  # noqa: PLC0415

    class Book:
        def assignments(self) -> list[tuple[str, str]]:
            return [(ORG, WG)]

    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env, existing=True, age_s=60.0)  # B (session 1) adopted it a minute ago
        assert await prlinks.round(ck.contexts) == 0
        assert ck.store.links == []
        wk = scope_key("wg", WG, 1)
        tag = crypto.pr_link_tag(crypto.pr_link_key(wk), "owner/repo", 7)
        creator = session_id(2)
        binding: dict[str, Any] = {"wg_id": WG, "epoch": 1, "tag": tag, "task_id": TASK, "origin": f"device:{creator}"}
        created = crypto.seal_pr_link(crypto.pr_link_body_key(wk), **binding, repo="Owner/Repo", number=7)
        ck.store.stored[(1, tag)] = {"session_id": creator, "epoch": 1, "tag": tag, "sealed": created}  # A arrives
        async with env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET updated_at = %s WHERE id = %s",
                (NOW - timedelta(seconds=store.ADOPTED_WAIT_S + 1.0), op_id),
            )
        assert await prlinks.round(ck.contexts) == 1
        assert ck.store.stored[(1, tag)]["sealed"] == created
        assert any(f"pr_link_registered operation_id={op_id}" in line for line in ck.lines)
        pulls = HubPulls(ck.contexts.hub, ck.contexts.db, ck.contexts.sessions.storage_key, Book(), ck.lines.append)
        assert await pulls.find("Owner/Repo", 7, ORG) == Owner(ORG, WG, TASK, creator)
        assert store.ADOPTED_WAIT_S is LINK_WAIT_S  # one bound, defined once (`ci.bounds`)

    run(rig, body)


async def undecided(env: Any, op_id: str) -> str:
    """Make `op_id` an undecided find that the `POST` of an operation of session 2, which still runs, may have opened;
    the ID of that `POST`'s row."""
    from psycopg.types.json import Jsonb  # noqa: PLC0415

    post = uuid7()
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at)"
            " SELECT %s, %s, %s, lower(params->>'repo'), 'owner:a', 'b', %s FROM runner.operation WHERE id = %s",
            (post, uuid7(), session_id(2), NOW, op_id),
        )
        await conn.execute(
            "UPDATE runner.operation SET result = result || %s WHERE id = %s", (Jsonb({"undecided_by": [post]}), op_id)
        )
    return post


def sealed_as(ck: Any, repo: str, sealed: Any) -> bool:
    """Whether the body of session 1's pull request 7 of `repo` is sealed as adopted."""
    wk = scope_key("wg", WG, 1)
    tag = crypto.pr_link_tag(crypto.pr_link_key(wk), repo.lower(), 7)
    origin = f"device:{session_id(1)}"
    binding: dict[str, Any] = {"wg_id": WG, "epoch": 1, "tag": tag, "task_id": TASK, "origin": origin}
    found = crypto.open_pr_link_body(
        crypto.pr_link_body_key(wk),
        crypto.pr_link_key(wk),
        **binding,
        sealed=sealed if sealed is not None else ck.store.stored[(1, tag)]["sealed"],
    )
    return found[2]


@pytest.mark.parametrize("links_first", [True, False])
def test_an_undecided_find_is_registered_at_once_and_again_as_the_creation_it_is(
    rig: Rig, *, links_first: bool
) -> None:
    """Session 1 found a pull request open that it or session 2 opened. The hub learns at once that session 1 works on
    it (`adopted`); decided to be session 1's, its involvement and its link say created, whichever round asks first -
    also those registered as adopted after `ADOPTED_WAIT_S` before (`late`)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True, age_s=60.0)
        late = await succeeded_pull(env, 2, repo="Owner/Late", existing=True)  # past the wait
        posts = [await undecided(env, mine), await undecided(env, late)]
        assert await involvement.round(ck.contexts) == 2
        assert {key: sent["role"] for key, sent in ck.store.involved.items()} == {mine: "adopted", late: "adopted"}
        assert sealed_as(ck, "owner/repo", ck.store.involved[mine]["sealed"])  # its body says so too
        assert await prlinks.round(ck.contexts) == 1
        assert sealed_as(ck, "owner/late", None)
        assert await involvement.round(ck.contexts) == 0  # registered: nothing due while nobody knows more
        async with env.pool.connection() as conn:  # session 2's POST opened nothing
            await conn.execute(
                "UPDATE runner.creation_post SET outcome = 'refused', ended_at = now() WHERE id = ANY(%s::uuid[])",
                (posts,),
            )
        rounds = [prlinks.round, involvement.round]
        for step in rounds if links_first else rounds[::-1]:
            assert await step(ck.contexts) == 2
        assert {key: sent["role"] for key, sent in ck.store.involved.items()} == {mine: "created", late: "created"}
        assert not sealed_as(ck, "owner/repo", None)
        assert not sealed_as(ck, "owner/late", None)
        assert [await step(ck.contexts) for step in rounds] == [0, 0]

    run(rig, body)


def test_a_find_decided_while_its_registration_is_on_its_way_is_due_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision falls between the round's read of its work and the hub's answer: the registration that said adopted
    is not done, and the next round says created."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        send = prlinks.send

        async def meanwhile(contexts: ContextEnv, target: str, sent: dict[str, object]) -> None:
            await send(contexts, target, sent)
            async with env.pool.connection() as conn:
                await creations.end(conn, post, "refused")
                await creations.settle(conn)

        monkeypatch.setattr(prlinks, "send", meanwhile)
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[mine]["role"] == "adopted"
        assert ck.contexts.involved.is_set()
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[mine]["role"] == "created"
        assert await involvement.round(ck.contexts) == 0

    run(rig, body)


def test_the_end_of_an_operation_tells_the_hub_who_opened_a_pull_request_without_a_poll(rig: Rig) -> None:
    """The involvement loop sleeps for an hour between its polls; the end of the other session's `POST` decides the
    find, and the hub has its creation at once."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True, age_s=60.0)
        post = await undecided(env, mine)
        env.context.pool = env.pool
        stopping = asyncio.Event()
        running = asyncio.create_task(tasks.loop(ck.contexts, stopping, poll=3600.0, outcome_poll=3600.0))

        async def told(role: str) -> None:
            while ck.store.involved.get(mine, {}).get("role") != role:
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(told("adopted"), 10)
            async with env.pool.connection() as conn:
                await creations.end(conn, post, "refused")
            await creations.decided(env.context, "Owner/Repo")
            await asyncio.wait_for(told("created"), 10)
        finally:
            stopping.set()
            await asyncio.wait_for(running, 10)

    run(rig, body)


@pytest.mark.parametrize("kind", ["involvement", "link"])
@pytest.mark.parametrize("answer", ["lost", "refused"])
def test_a_find_decided_while_its_registration_fails_is_due_at_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, kind: str, answer: str
) -> None:
    """The decision falls while the registration as adopted is on its way, and the hub does not take that one: what the
    adoption would have waited, or that it was refused, does not hold back the creation, which goes out at once."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        step, wake = (
            (involvement.round, ck.contexts.involved) if kind == "involvement" else (prlinks.round, ck.contexts.wake)
        )
        send = prlinks.send

        async def meanwhile(_contexts: ContextEnv, _target: str, _sent: dict[str, object]) -> None:
            monkeypatch.setattr(prlinks, "send", send)
            async with env.pool.connection() as conn:
                await creations.end(conn, post, "refused")
                await creations.settle(conn)
            raise transport_error() if answer == "lost" else HubRefusal(403, "forbidden")

        monkeypatch.setattr(prlinks, "send", meanwhile)
        assert await step(ck.contexts) == 1
        assert wake.is_set()
        assert await step(ck.contexts) == 1  # no backoff
        if kind == "involvement":
            assert ck.store.involved[mine]["role"] == "created"
        else:
            assert not sealed_as(ck, "owner/repo", None)
        assert await step(ck.contexts) == 0

    run(rig, body)


@pytest.mark.parametrize("kind", ["involve", "link"])
def test_a_find_decided_after_its_registration_was_refused_goes_out_as_the_creation(rig: Rig, kind: str) -> None:
    """The hub refused the adoption and that is stored before the find is decided: the refusal was the adoption's, so
    the creation is registered, and a creation the hub refuses itself is not asked again."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        step = involvement.round if kind == "involve" else prlinks.round
        ck.store.refuse[kind] = (403, "forbidden")
        assert await step(ck.contexts) == 1
        assert await step(ck.contexts) == 0
        del ck.store.refuse[kind]
        async with env.pool.connection() as conn:
            await creations.end(conn, post, "refused")
        assert await step(ck.contexts) == 1
        if kind == "involve":
            assert ck.store.involved[mine]["role"] == "created"
        else:
            assert not sealed_as(ck, "owner/repo", None)
        other = await succeeded_pull(env, 2, number=8)
        ck.store.refuse[kind] = (403, "forbidden")
        assert await step(ck.contexts) == 1
        del ck.store.refuse[kind]
        assert await step(ck.contexts) == 0
        assert any(f"refused code=forbidden operation_id={other}" in line for line in ck.lines)

    run(rig, body)


def test_a_creator_s_link_refused_for_an_adoption_is_sent_again_after_its_row(rig: Rig) -> None:
    """The link of a pull request this session created met the link of another task's adoption: `id_conflict`. The hub
    gives the session that link with its `created` row, so the link is registered then, without a poll and once."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        op_id = await succeeded_pull(env)
        ck.store.refuse["link"] = (409, "id_conflict")
        assert await prlinks.round(ck.contexts) == 1
        del ck.store.refuse["link"]
        assert await prlinks.round(ck.contexts) == 0  # put off: due after its backoff, or with the row
        ck.contexts.wake.clear()
        assert await involvement.round(ck.contexts) == 1
        assert ck.contexts.wake.is_set()
        assert await prlinks.round(ck.contexts) == 1
        async with env.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT state, tag IS NOT NULL FROM runner.context_pr_link WHERE operation_id = %s", (op_id,)
            )
            assert await cur.fetchone() == ("done", True)
        assert await prlinks.round(ck.contexts) == 0

    run(rig, body)


def test_a_backlog_larger_than_one_round_needs_no_poll(rig: Rig) -> None:
    """More registrations are due than a round of each loop takes (16 links, 50 rows), and both loops sleep for an hour
    between their polls: the newest creation is at the hub with its row and its link all the same."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        for number in range(1, 61):
            await succeeded_pull(env, number, number=number)
        newest = await succeeded_pull(env, 61, repo="Owner/Newest")
        stopping = asyncio.Event()
        running = asyncio.create_task(tasks.loop(ck.contexts, stopping, poll=3600.0, outcome_poll=3600.0))

        async def told() -> None:
            while newest not in ck.store.involved or len(ck.store.links) < 61:
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(told(), 60)
            assert not sealed_as(ck, "owner/newest", None)
        finally:
            stopping.set()
            await asyncio.wait_for(running, 10)

    run(rig, body)


def test_a_find_decided_before_its_round_names_its_role_goes_out_once_as_the_creation(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision falls after the round read the find as an adoption and before it names the role: the same round says
    created, and the find is never taken for an earlier creation of its session."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        listed = involvement.core_repos

        async def meanwhile(contexts: ContextEnv) -> Any:
            async with env.pool.connection() as other:
                await creations.end(other, post, "refused")
                await creations.settle(other)
            return await listed(contexts)

        monkeypatch.setattr(involvement, "core_repos", meanwhile)
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[mine]["role"] == "created"
        assert not any("reason=own_creation" in line for line in ck.lines)
        assert await involvement.round(ck.contexts) == 0

        async with env.pool.connection() as conn:
            assert not await store.own_creation(conn, mine)  # the creation is no earlier one of itself
        again = await succeeded_pull(env, 2, existing=True)
        async with env.pool.connection() as conn:
            assert await store.own_creation(conn, again)

    run(rig, body)


def test_a_find_decided_while_its_round_reads_the_store_is_no_second_creation(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decision falls after the round read the find as an adoption and before it asks whether its session has the
    creation already: the creation it finds then is the find itself, which is registered as created."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        asked = store.own_creation

        async def meanwhile(conn: Any, operation_id: str) -> bool:
            monkeypatch.setattr(store, "own_creation", asked)
            async with env.pool.connection() as other:
                await creations.end(other, post, "refused")
                await creations.settle(other)
            return await asked(conn, operation_id)

        monkeypatch.setattr(store, "own_creation", meanwhile)
        assert await involvement.round(ck.contexts) == 1
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[mine]["role"] == "created"
        assert await involvement.round(ck.contexts) == 0

    run(rig, body)


def test_a_hub_that_does_not_change_a_role_yet_is_asked_again_for_the_creation(rig: Rig) -> None:
    """A hub from before the change of role refuses the creation an adoption turned out to be with `id_conflict`: it is
    due again after the backoff, and the updated hub has it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True)
        post = await undecided(env, mine)
        assert await involvement.round(ck.contexts) == 1
        async with env.pool.connection() as conn:
            await creations.end(conn, post, "refused")
        ck.store.refuse["involve"] = (409, "id_conflict")
        assert await involvement.round(ck.contexts) == 1
        assert await involvement.round(ck.contexts) == 0  # waits for its backoff
        assert ck.store.involved[mine]["role"] == "adopted"
        del ck.store.refuse["involve"]
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_pr_involvement SET next_at = NULL")
        assert await involvement.round(ck.contexts) == 1
        assert ck.store.involved[mine]["role"] == "created"

    run(rig, body)


@pytest.mark.parametrize("first", ["involvement", "link"])
def test_whichever_round_decides_a_find_first_starts_the_other(rig: Rig, first: str) -> None:
    """Both loops sleep for an hour between their polls. One of them settles the find before the end of the other
    session's `POST` is told: the caller told of it then finds nothing to decide, and the hub still has the involvement
    and the link of the creation at once."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        mine = await succeeded_pull(env, existing=True, age_s=60.0)
        post = await undecided(env, mine)
        env.context.pool = env.pool
        stopping = asyncio.Event()
        running = asyncio.create_task(tasks.loop(ck.contexts, stopping, poll=3600.0, outcome_poll=3600.0))

        async def until(done: Any) -> None:
            while not done():
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(until(lambda: mine in ck.store.involved), 10)
            await asyncio.wait_for(until(lambda: not ck.contexts.wake.is_set()), 10)
            await asyncio.sleep(0.2)  # both loops wait for their next poll
            assert ck.store.links == []  # the link of an adoption waits
            async with env.pool.connection() as conn:
                await creations.end(conn, post, "refused")
            (ck.contexts.involved if first == "involvement" else ck.contexts.wake).set()
            await asyncio.wait_for(until(lambda: ck.store.involved[mine]["role"] == "created"), 10)
            await asyncio.wait_for(until(lambda: ck.store.links), 10)
            assert not sealed_as(ck, "owner/repo", None)
        finally:
            stopping.set()
            await asyncio.wait_for(running, 10)

    run(rig, body)


def test_an_older_hub_gets_the_registration_without_the_sealed_body(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        ck.store.link_pointers = ["/sealed"]
        await succeeded_pull(env)
        assert await prlinks.round(ck.contexts) == 1
        [link] = ck.store.links
        assert set(link) == {"session_id", "epoch", "tag"}
        # a refusal at another field is no older hub: refused as before
        ck.store.link_pointers = ["/tag"]
        second = await succeeded_pull(env, 2)
        assert await prlinks.round(ck.contexts) == 1
        assert any(f"pr_link_refused code=request_invalid operation_id={second}" in line for line in ck.lines)
        ck.store.link_pointers = None
        ck.store.refuse["link"] = (400, "request_invalid")  # without pointers
        third = await succeeded_pull(env, 3)
        assert await prlinks.round(ck.contexts) == 1
        assert any(f"pr_link_refused code=request_invalid operation_id={third}" in line for line in ck.lines)
        assert len(ck.store.links) == 1

    run(rig, body)


def test_pull_request_registration_failures(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        first = await succeeded_pull(env)
        ck.hub.errors = [transport_error()]
        assert await prlinks.round(ck.contexts) == 1
        assert await prlinks.round(ck.contexts) == 0  # waits for its backoff
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_pr_link SET next_at = NULL")
        ck.hub.errors = [HubRefusal(404, "not_found")]  # an older hub: later again
        assert await prlinks.round(ck.contexts) == 1
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_pr_link SET next_at = NULL")
            cur = await conn.execute("SELECT attempts, state FROM runner.context_pr_link")
            assert await cur.fetchone() == (2, "pending")
        ck.store.refuse["link"] = (403, "forbidden")
        assert await prlinks.round(ck.contexts) == 1
        assert any(f"pr_link_refused code=forbidden operation_id={first}" in line for line in ck.lines)
        # a repository name the tag cannot take, and a workgroup without key
        await succeeded_pull(env, 3, repo="no-slash")
        assert await prlinks.round(ck.contexts) == 1
        assert any("code=params_invalid" in line for line in ck.lines)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
        await succeeded_pull(env, 4)
        assert await prlinks.round(ck.contexts) == 1
        assert any("key_missing" in line for line in ck.lines)

    run(rig, body)


def test_the_cache_refuses_a_name_that_is_no_object_id_and_the_default_sleep_waits(tmp_path: Path) -> None:
    from agent_runner.contexts import env as env_module  # noqa: PLC0415
    from agent_runner.contexts.cache import Cache  # noqa: PLC0415

    with pytest.raises(ValueError, match="object id"):
        Cache(tmp_path).directory("../x")
    asyncio.run(env_module._sleep(0))


def test_the_observer_without_an_installed_environment_only_marks_due(rig: Rig) -> None:
    async def body(env: Any) -> None:
        from .test_checkpoint import due_rows, observe  # noqa: PLC0415

        ck = await ckit(env)
        sid = await ck.pk.add_session(state="working")
        del env.context.context_env
        await observe(ck, sid, state="idle", at="2026-11-21T12:00:02.000Z")
        assert [row.session_id for row in await due_rows(ck)] == [sid]

    run(rig, body)
