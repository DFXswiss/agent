"""The first program's default models in the guest start (decisions/CLI-355.md decision 9, owner decision of
2026-12-23, rule E-76; `agent_runner.sessions.start.model_body`): the runner passes the hub's `decisions.default_models`
to every start and resume of the first program on `subscription` or `api_key` access, holds no model of its own for
them and refuses such a start visibly without them."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contract_version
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


# -- the hub's rule of the models' guest changes (decision 9, amendment of 2026-12-23; `start.known_model`) ---------

NEW_OPUS = "claude-opus-5-6"
NEEDS = {NEW_OPUS: "CLI-355-default-models", "claude-sonnet-5-6": "CLI-355-default-models"}
"""The rule of the example catalog: the two 5.6 models need the golden of `CLI-355-default-models`."""


@pytest.fixture
def golden(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The guest changes the golden of the VM holds (a new VM, `vm_id` None, is cloned from the current golden)."""
    found = {start.DEFAULT_MODELS.name}

    async def current_guest(_db: Any, vm_id: str | None, change: Any) -> bool:
        return vm_id is None or change.name in found

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return found


def known(choice: selection.Choice, wanted: Desired | None = None, env: Env | None = None) -> selection.Choice:
    return asyncio.run(start.known_model(env or Env(), wanted or desired(), choice, VM))


@pytest.mark.parametrize("access", ["subscription", "api_key"])
def test_a_model_the_golden_knows_is_passed_as_it_is(golden: set[str], access: str) -> None:
    """The VM's golden holds the change the hub names for the model: nothing changes, required or not."""
    decided.install({"model_guest_changes": NEEDS})
    for required in (False, True):
        choice = selection.Choice(access=access, model_id=NEW_OPUS)
        assert known(choice, desired(model_id_pref=NEW_OPUS, model_required=required)) == choice


def test_a_preferred_model_the_golden_does_not_know_is_left_out_and_logged(golden: set[str]) -> None:
    """A VM of an older golden (CLI 2.1.330, no `CLI-355-default-models`) and a model that arrives as an unbound
    preference (`model_required` false, no binding) - the guard branch: a hub of this change binds a role or executor
    model with the session's first order, so it sends none such. The start goes on without `--model`, so the older
    program runs its own default - never the 5.6 model by ID, which it does not know - and the record names no model;
    logged `model_guest_unsupported`."""
    decided.install({"model_guest_changes": NEEDS})
    golden.clear()
    env = Env()
    found = known(selection.Choice(access="subscription", model_id=NEW_OPUS), desired(model_id_pref=NEW_OPUS), env)
    assert (found.access, found.model_id) == ("subscription", None)
    assert env.lines == [
        f"model_guest_unsupported session_id={SID} vm_id={VM} model_id={NEW_OPUS} change=CLI-355-default-models"
    ]
    # and the body of such a start: no model, no default variables (the older guest refuses them)
    assert body(found, desired(model_id_pref=NEW_OPUS), env=env) == {
        "access": "subscription",
        "model_id": None,
        "env": {},
    }


@pytest.mark.parametrize("bound", [False, True])
def test_a_required_model_the_golden_does_not_know_fails_the_start_visibly(golden: set[str], bound: bool) -> None:
    """A model a person chose, a `subagent.request` model, or a binding (a session bound to the 5.6 model that resumes
    or moves to a VM of an older golden; ADR-641 section 2, ADR-791): never replaced, never passed to a program that
    does not know it - the start fails `agent_start_failed` with the change in its details."""
    decided.install({"model_guest_changes": NEEDS})
    golden.clear()
    fields: dict[str, Any] = {"model_id_pref": NEW_OPUS, "model_required": True}
    if bound:
        fields.update(bound_family="claude", bound_model_id=NEW_OPUS)
    env = Env()
    with pytest.raises(start.StartFailed) as failed:
        known(selection.Choice(access="api_key", model_id=NEW_OPUS), desired(**fields), env)
    assert failed.value.reason == "agent_start_failed"
    details = dict(failed.value.details or {})
    assert (details["step"], details["model_guest_change"]) == ("model", "CLI-355-default-models")
    assert NEW_OPUS in str(details["cause"])
    assert env.lines == []


def test_a_model_the_rule_names_no_change_for_runs_on_any_golden(golden: set[str]) -> None:
    """The 5.5 models and every other model of the catalog name no guest change: an older golden runs them by ID, as
    before; an empty rule (a catalog without such a model) changes nothing either."""
    golden.clear()
    for rule in (NEEDS, {}):
        decided.install({"model_guest_changes": rule})
        choice = selection.Choice(access="subscription", model_id="claude-opus-5-5")
        assert known(choice, desired(model_id_pref="claude-opus-5-5", model_required=True)) == choice
        none = selection.Choice(access="subscription", model_id=None)
        assert known(none) == none


def test_a_change_this_tree_does_not_know_is_held_by_no_golden(golden: set[str]) -> None:
    """The hub may name a change of a later tree: no golden of this device holds it, also not a new VM (`vm_id` None),
    so its model is left out or refused, never passed on (`guest_features.holds_change`)."""
    decided.install({"model_guest_changes": {NEW_OPUS: "LATER-CHANGE-OF-ANOTHER-TREE"}})
    golden.add("LATER-CHANGE-OF-ANOTHER-TREE")
    assert not asyncio.run(guest_features.holds_change(None, None, "LATER-CHANGE-OF-ANOTHER-TREE"))
    found = known(selection.Choice(access="subscription", model_id=NEW_OPUS), desired(model_id_pref=NEW_OPUS))
    assert found.model_id is None


def test_the_known_guest_changes_are_read_once_and_asked_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Second review of #2229, L3: the change names of the installed tree are read once, when the module is imported
    (`guest_features.KNOWN_CHANGES`, the change files `contract_version.changes` lists); `holds_change` asks the
    filesystem nothing on the event loop - a known name asks only the VM's golden record, and a name the tree has no
    change file for is held by no golden, also not by a new VM (fail closed)."""
    assert set(guest_features.KNOWN_CHANGES) == set(contract_version.changes())
    assert start.DEFAULT_MODELS.name in guest_features.KNOWN_CHANGES
    asked: list[tuple[str | None, Any]] = []

    async def current_guest(_db: Any, vm_id: str | None, change: Any) -> bool:
        asked.append((vm_id, change))
        return True

    def no_filesystem(_path: Path) -> bool:
        raise AssertionError("holds_change asked the filesystem")

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    monkeypatch.setattr(Path, "is_file", no_filesystem)
    assert asyncio.run(guest_features.holds_change(None, VM, start.DEFAULT_MODELS.name))
    for vm_id in (VM, None):
        assert not asyncio.run(guest_features.holds_change(None, vm_id, "LATER-CHANGE-OF-ANOTHER-TREE"))
    monkeypatch.undo()
    assert asked == [(VM, guest_features.KNOWN_CHANGES[start.DEFAULT_MODELS.name])]


@pytest.mark.parametrize("held", [None, "without"])
def test_without_the_hub_s_rule_a_credential_start_fails_visibly(golden: set[str], held: str | None) -> None:
    """No device default (ADR-820 section 4): without `model_guest_changes` - an older hub, or none in its decisions -
    the start of the first program on a credential access fails naming the missing decision, in `known_model` and in
    `model_body`, never by passing the model on; a platform start does not need it."""
    without = {name: value for name, value in decided.PLATFORM.items() if name != "model_guest_changes"}
    if held is None:
        decided.install(base=None)
    else:
        decided.install(base=without)
    expected = "decisions" if held is None else "model_guest_changes"
    for call in (
        lambda: known(selection.Choice(access="api_key", model_id=NEW_OPUS)),
        lambda: body(selection.Choice(access="api_key", model_id=None)),
    ):
        with pytest.raises(start.StartFailed) as failed:
            call()
        details = dict(failed.value.details or {})
        assert (failed.value.reason, details["decision_missing"]) == ("agent_start_failed", expected)
    platform = selection.Choice(access="platform", model_id="m", env={"ANTHROPIC_MODEL": "m"})
    assert known(platform) == platform


def test_the_default_models_go_only_to_a_guest_that_knows_both(golden: set[str]) -> None:
    """When the hub's Opus default is the 5.6 model (the later change of the rollout amendment to decision 9): a guest
    with `CLI-355-default-models` takes the two variables and knows it; a guest that takes the variables but lacks the
    change a default model needs (a rule naming another change) fails the start visibly - the two variables count only
    together, so one is never left out."""
    decided.install({"model_guest_changes": NEEDS, "default_models.opus": NEW_OPUS})
    found = body(selection.Choice(access="subscription", model_id=None))
    assert found["env"] == {
        "ANTHROPIC_DEFAULT_OPUS_MODEL": NEW_OPUS,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-5",
    }
    decided.install({"model_guest_changes": {NEW_OPUS: "ADR-1905"}, "default_models.opus": NEW_OPUS})
    with pytest.raises(start.StartFailed) as failed:
        body(selection.Choice(access="subscription", model_id=None))
    assert dict(failed.value.details or {})["model_guest_change"] == "ADR-1905"
    golden.add("ADR-1905")
    found = body(selection.Choice(access="subscription", model_id=None))
    assert found["env"]["ANTHROPIC_DEFAULT_OPUS_MODEL"] == NEW_OPUS


# -- through the two places that build a guest start body: `Starter.start` and `Resumer.resume` ---------------------

WITHOUT = {name: value for name, value in decided.PLATFORM.items() if not name.startswith("default_models.")}
"""The test device's decisions without `default_models` (an older hub, or a catalog without the field)."""


@pytest.fixture
def own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's API key record opens (`access.owner_opened`) and is still cached when a resume delivers it
    (`access.record_present`, tested on the real cache in `test_program_provision.py` and `test_orders.py`): its
    storage is not what these tests are about."""

    async def opened(_env: Any, _owner: str, _kind: str, _record: str | None) -> access.Opened:
        return access.Opened("test-own-key-not-real", 1)

    async def present(*_args: object) -> bool:
        return True

    monkeypatch.setattr(access, "owner_opened", opened)
    monkeypatch.setattr(access, "record_present", present)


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


def test_a_start_through_the_starter_applies_the_hub_s_rule_to_the_vm_it_starts_on(rig: Rig, own_key: None) -> None:
    """`Starter.start` on a VM of an older golden (no `CLI-355-default-models`): the 5.6 model as an unbound preference
    (the guard) is left out - the guest request and the session record name no model -, the same model required fails
    the start before any guest session exists; on a VM of the new golden the required model is passed by ID with the
    hub's default models."""

    async def main() -> None:
        async with rig.env(standard_world()) as env:
            found = await kit(env)
            await without_the_change(env.pool)
            starter = start.Starter(found.session_env)
            decided.install({"model_guest_changes": NEEDS})
            report = await starter.start(kit_desired(1, model_access_pref="api_key", model_id_pref=NEW_OPUS))
            assert report.started, found.lines
            [request] = creates(found.guest)
            assert request["model"] == {"access": "api_key", "model_id": None, "env": {}}
            assert (await found.stored(session_id(1))).model_id is None
            # `SessionEnv.line` writes `runner.session <text>` into the kit's log
            assert any(line.startswith("runner.session model_guest_unsupported ") for line in found.lines)
            required = kit_desired(2, model_access_pref="api_key", model_id_pref=NEW_OPUS, model_required=True)
            report = await starter.start(required)
            assert (report.started, report.reason) == (False, "agent_start_failed")
            assert len(creates(found.guest)) == 1
            await with_the_change(env.pool)
            required = kit_desired(3, model_access_pref="api_key", model_id_pref=NEW_OPUS, model_required=True)
            report = await starter.start(required)
            assert report.started, found.lines
            opus = decided.PLATFORM["default_models.opus"]
            sent = {"ANTHROPIC_DEFAULT_OPUS_MODEL": opus, "ANTHROPIC_DEFAULT_SONNET_MODEL": "claude-sonnet-5-5"}
            assert creates(found.guest)[-1]["model"] == {"access": "api_key", "model_id": NEW_OPUS, "env": sent}

    asyncio.run(main())


def test_a_session_bound_to_the_5_6_model_never_resumes_on_an_older_golden(rig: Rig, own_key: None) -> None:
    """ADR-791: a session bound to the 5.6 model (its binding is its required model) that resumes on a VM of an older
    golden fails visibly - no guest session, no other model -; on a VM of the new golden it resumes on its model."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        await without_the_change(env.pool)
        senv = pk.kit.session_env
        first = await pk.add_session(state="suspended")
        second = await pk.add_session(2, state="suspended")
        before = dict(senv.desired or {})
        listed = [item for item in before.get("sessions", []) if item.get("session_id") not in (first, second)]
        bound = {"bound_family": "claude", "bound_model_id": NEW_OPUS, "model_id_pref": NEW_OPUS}
        ordered = [
            wire(kit_desired(n, state="suspended", model_access_pref="api_key", model_required=True, **bound))
            for n in (1, 2)
        ]
        senv.desired = {**before, "sessions": [*listed, *ordered]}
        decided.install({"model_guest_changes": NEEDS})
        assert await Resumer(senv).resume(await pk.session(first)) == "agent_start_failed"
        assert (await pk.session(first)).state == "failed"
        assert creates(pk.guest) == []
        await with_the_change(env.pool)
        assert await Resumer(senv).resume(await pk.session(second)) == "resumed"
        [request] = creates(pk.guest)
        assert request["model"]["model_id"] == NEW_OPUS

    run_prompts(rig, body)
