"""The first program's default models in the guest start (decisions/CLI-355.md decision 9, owner decision of
2026-12-23, rule E-76; `agent_runner.sessions.start.model_body`): the runner passes the hub's `decisions.default_models`
to every start and resume of the first program on `subscription` or `api_key` access, holds no model of its own for
them and refuses such a start visibly without them."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.model import selection
from agent_runner.sessions import start
from agent_runner.sessions.desired import Desired, Program
from agent_runner.subagents import guest_features
from tests.platform.runner import decided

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
