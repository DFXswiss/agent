"""The first program's default models in the guest start (decisions/CLI-355.md decision 9, owner decision of
2026-12-23, rule E-76; `agent_runner.sessions.start.model_body`): the runner passes the hub's `decisions.default_models`
to every start and resume of the first program on `subscription` or `api_key` access, holds no model of its own for
them and refuses such a start visibly without them."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.model import access, selection
from agent_runner.prompts.resume import Resumer
from agent_runner.sessions import start
from agent_runner.sessions.desired import Desired, Program
from agent_runner.subagents import guest_features
from tests.platform.runner import decided

from ..prompts.kit import run as run_prompts
from ..prompts.kit import setup
from ..reconcile.rig import Rig, standard_world
from .kit import desired as kit_desired
from .kit import kit, session_id, wire

SID = "01930028-0000-7000-8000-000000000028"
VM = "vm-0000abcd"
HUB = {"default_models.opus": "opus-of-the-hub", "default_models.sonnet": "sonnet-of-the-hub"}
SENT = {"ANTHROPIC_DEFAULT_OPUS_MODEL": "opus-of-the-hub", "ANTHROPIC_DEFAULT_SONNET_MODEL": "sonnet-of-the-hub"}


class Env:
    """What `model_body` reads of the session environment: the store (only passed to the guest check) and the log."""

    db: Any = None

    def __init__(self) -> None:
        self.lines: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(text)


def desired(**changes: Any) -> Desired:
    fields: dict[str, Any] = {
        "session_id": SID,
        "task_id": "0193001e-0000-7000-8000-00000000001e",
        "org_id": "01930001-0000-7000-8000-000000000001",
        "wg_id": "01930002-0000-7000-8000-000000000002",
        "state": "requested",
        "parent_session_id": None,
        "depth": 0,
        "owner_id": "0193000a-0000-7000-8000-00000000000a",
        "model_access_pref": "auto",
        "model_id_pref": None,
        "vm_cpus": 4,
    }
    fields.update(changes)
    return Desired(**fields)


@pytest.fixture
def current(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Whether the guest of the VM has the change `CLI-355-default-models` (as the golden of the VM names it)."""
    found = {"applies": True}

    async def current_guest(_db: Any, vm_id: str | None, change: Any) -> bool:
        assert change == start.DEFAULT_MODELS
        return vm_id is None or found["applies"]

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return found


def body(
    choice: selection.Choice, wanted: Desired | None = None, vm_id: str | None = VM, env: Env | None = None
) -> Any:
    return asyncio.run(start.model_body(env or Env(), wanted or desired(), choice, vm_id))


@pytest.mark.parametrize("access", ["subscription", "api_key"])
@pytest.mark.parametrize("model", [None, "claude-opus-5-6"])
def test_a_credential_access_gets_the_hub_s_default_models_unchanged(
    current: dict[str, bool], access: str, model: str | None
) -> None:
    """Every start of the first program on a credential access, with a chosen model by ID or none (which stays unbound
    and passes no `--model`): the model and access as chosen, the model environment the hub's two values."""
    decided.install(HUB)
    found = body(selection.Choice(access=access, model_id=model))
    assert found == {"access": access, "model_id": model, "env": SENT}
    # a new VM is cloned from the current golden: the change holds there
    assert body(selection.Choice(access=access, model_id=model), vm_id=None)["env"] == SENT


def test_the_platform_access_keeps_its_own_model_environment(current: dict[str, bool]) -> None:
    """The platform access sets every model slot to its chosen model (05-runner.md section 10.3): nothing is added."""
    decided.install(HUB)
    chosen = dict.fromkeys(("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL"), "deepseek/deepseek-v4-pro")
    found = body(selection.Choice(access="platform", model_id="deepseek/deepseek-v4-pro", env=chosen))
    assert found["env"] == chosen


@pytest.mark.parametrize(
    "wanted",
    [
        desired(agent_program="codex-app-server"),
        desired(agent_program="antigravity-cli"),
        desired(program=Program(model_id=None, models_allowed=(("m", 1),), permitted_kinds=(), disabled_tools=())),
    ],
)
def test_a_further_program_gets_no_default_models(current: dict[str, bool], wanted: Desired) -> None:
    """A session of a further program runs the hub's `program` and takes no model environment."""
    decided.install(HUB)
    assert body(selection.Choice(access="api_key", model_id=None), wanted)["env"] == {}


def test_a_pinned_first_program_gets_them_like_an_unpinned_one(current: dict[str, bool]) -> None:
    decided.install(HUB)
    assert (
        body(selection.Choice(access="subscription", model_id=None), desired(agent_program="claude-code"))["env"]
        == SENT
    )


def test_an_older_guest_gets_none_and_is_logged(current: dict[str, bool]) -> None:
    """A VM of an older golden: its contract refuses the two variables on a credential access, and its program is the
    older pin; the start goes on without them, logged `default_models_unsupported`."""
    decided.install(HUB)
    current["applies"] = False
    env = Env()
    found = body(selection.Choice(access="subscription", model_id=None), env=env)
    assert found["env"] == {}
    assert env.lines == [f"default_models_unsupported session_id={SID} vm_id={VM}"]


@pytest.mark.parametrize("held", [None, {}])
def test_without_the_hub_s_values_the_start_fails_visibly(
    current: dict[str, bool], held: dict[str, Any] | None
) -> None:
    """No device default (ADR-820 section 4): without `decisions.default_models` - an older hub, or a catalog without
    `first_program_defaults` - the start fails `agent_start_failed` naming the missing decision, never with a model of
    the device's own; a platform start does not need them."""
    base = {name: value for name, value in decided.PLATFORM.items() if not name.startswith("default_models.")}
    if held is None:
        decided.install(base=None)
    else:
        decided.install(held, base=base)
    with pytest.raises(start.StartFailed) as failed:
        body(selection.Choice(access="api_key", model_id=None))
    assert failed.value.reason == "agent_start_failed"
    details = dict(failed.value.details or {})
    expected = "decisions" if held is None else "default_models.opus"
    assert (details["step"], details["decision_missing"]) == ("model", expected)
    assert f"decision_missing {expected}" in str(details["cause"])
    assert body(selection.Choice(access="platform", model_id="m", env={"ANTHROPIC_MODEL": "m"}))["env"] == {
        "ANTHROPIC_MODEL": "m"
    }


@pytest.mark.parametrize("held", [None, {}])
def test_without_the_hub_s_values_an_older_guest_is_refused_as_well(
    current: dict[str, bool], held: dict[str, Any] | None
) -> None:
    """An older hub and a VM of an older golden together (a hub rolled back): the decision is required before the
    guest is asked, so the start fails `agent_start_failed` naming the missing decision and nothing is logged as
    `default_models_unsupported`."""
    base = {name: value for name, value in decided.PLATFORM.items() if not name.startswith("default_models.")}
    if held is None:
        decided.install(base=None)
    else:
        decided.install(held, base=base)
    current["applies"] = False
    env = Env()
    with pytest.raises(start.StartFailed) as failed:
        body(selection.Choice(access="subscription", model_id=None), env=env)
    assert failed.value.reason == "agent_start_failed"
    expected = "decisions" if held is None else "default_models.opus"
    assert dict(failed.value.details or {})["decision_missing"] == expected
    assert env.lines == []


# -- through the two places that build a guest start body: `Starter.start` and `Resumer.resume` ---------------------

WITHOUT = {name: value for name, value in decided.PLATFORM.items() if not name.startswith("default_models.")}
"""The test device's decisions without `default_models` (an older hub, or a catalog without the field)."""


@pytest.fixture
def own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's API key record opens (`access.owner_opened`): its storage is not what these tests are about."""

    async def opened(_env: Any, _owner: str, _kind: str) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    monkeypatch.setattr(access, "owner_opened", opened)


async def with_the_change(pool: Any) -> None:
    """The golden of the kit's VMs holds a guest with the change `CLI-355-default-models`."""
    async with pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([start.DEFAULT_MODELS.name],))


async def without_the_change(pool: Any) -> None:
    """The golden of the kit's VMs holds an older guest, without the change `CLI-355-default-models`."""
    async with pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", ([],))


def creates(guest: Any) -> list[dict[str, Any]]:
    return [value for name, value in guest.calls if name == "create_session"]


def test_a_start_through_the_starter_sends_the_hub_s_default_models_or_fails_visibly(rig: Rig, own_key: None) -> None:
    """The guest request of `Starter.start` carries the hub's two values for a session of the first program on its
    owner's API key; without them the start fails `agent_start_failed` before any guest session exists."""

    async def main() -> None:
        async with rig.env(standard_world()) as env:
            found = await kit(env)
            await with_the_change(env.pool)
            starter = start.Starter(found.session_env)
            decided.install(HUB)
            report = await starter.start(kit_desired(1, model_access_pref="api_key"))
            assert report.started, found.lines
            [request] = creates(found.guest)
            assert request["model"] == {"access": "api_key", "model_id": None, "env": SENT}
            decided.install(base=WITHOUT)
            report = await starter.start(kit_desired(2, model_access_pref="api_key"))
            assert (report.started, report.reason) == (False, "agent_start_failed")
            assert len(creates(found.guest)) == 1
            assert (await found.transitions(session_id(2)))[-1] == ("failed", "agent_start_failed")
            # without them on a VM of an older golden as well (a hub rolled back): refused, not started without them
            await without_the_change(env.pool)
            report = await starter.start(kit_desired(3, model_access_pref="api_key"))
            assert (report.started, report.reason) == (False, "agent_start_failed")
            assert len(creates(found.guest)) == 1
            assert not any("default_models_unsupported" in line for line in found.lines)

    asyncio.run(main())


def test_a_resume_through_the_resumer_sends_the_hub_s_default_models_or_fails_visibly(rig: Rig, own_key: None) -> None:
    """The guest request of `Resumer.resume` carries the hub's two values for the VM it resumes on; without them the
    session fails `agent_start_failed` and no guest session is created."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        await with_the_change(env.pool)
        senv = pk.kit.session_env
        first = await pk.add_session(state="suspended")
        second = await pk.add_session(2, state="suspended")
        third = await pk.add_session(3, state="suspended")
        before = dict(senv.desired or {})
        ids = (first, second, third)
        listed = [item for item in before.get("sessions", []) if item.get("session_id") not in ids]
        ordered = [wire(kit_desired(n, state="suspended", model_access_pref="api_key")) for n in (1, 2, 3)]
        senv.desired = {**before, "sessions": [*listed, *ordered]}
        decided.install(HUB)
        assert await Resumer(senv).resume(await pk.session(first)) == "resumed"
        [request] = creates(pk.guest)
        assert request["model"] == {"access": "api_key", "model_id": None, "env": SENT}
        decided.install(base=WITHOUT)
        assert await Resumer(senv).resume(await pk.session(second)) == "agent_start_failed"
        assert (await pk.session(second)).state == "failed"
        assert len(creates(pk.guest)) == 1
        # without them on a VM of an older golden as well (a hub rolled back): refused, not resumed without them
        await without_the_change(env.pool)
        assert await Resumer(senv).resume(await pk.session(third)) == "agent_start_failed"
        assert (await pk.session(third)).state == "failed"
        assert len(creates(pk.guest)) == 1
        assert not any("default_models_unsupported" in line for line in pk.lines)

    run_prompts(rig, body)
