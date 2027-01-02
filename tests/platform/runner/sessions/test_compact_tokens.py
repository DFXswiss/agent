"""At how many tokens a session compacts its conversation, in the runner (ADR-5798): the hub's `compact_tokens` of the
device state reaches the guest with every start and resume, unchanged and for every program; without it nothing is named,
and a guest without the change `EARLY-COMPACTION` gets none and starts as before."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.model import selection
from agent_runner.prompts.resume import Resumer
from agent_runner.sessions import start
from agent_runner.sessions.desired import desired_sessions
from agent_runner.subagents import guest_features

from ..prompts.kit import run as run_prompts
from ..prompts.kit import setup
from ..reconcile.rig import Rig
from .kit import desired, wire

TOKENS = 150_000
VM = "vm-0000abcd"
PLATFORM = selection.Choice(access="platform", model_id="m", env={"ANTHROPIC_MODEL": "m"})


class Env:
    """What `model_body` reads of the session environment."""

    db: Any = None

    def __init__(self) -> None:
        self.lines: list[str] = []

    def line(self, text: str) -> None:
        self.lines.append(text)


@pytest.fixture
def golden(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The names of the guest changes the golden of the VM holds."""
    found = {start.EARLY_COMPACTION.name}

    async def current_guest(_db: Any, _vm_id: str | None, change: Any) -> bool:
        return change.name in found

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return found


@pytest.mark.parametrize("program", [None, "claude-code", "codex-app-server", "antigravity-cli"])
def test_the_hubs_number_goes_to_the_guest_of_every_program(golden: set[str], program: str | None) -> None:
    env = Env()
    wanted = desired(1, agent_program=program)
    plain = asyncio.run(start.model_body(env, wanted, PLATFORM, VM))
    assert "compact_tokens" not in plain
    early = asyncio.run(start.model_body(env, desired(1, agent_program=program, compact_tokens=TOKENS), PLATFORM, VM))
    assert early == {**plain, "compact_tokens": TOKENS}
    assert env.lines == []


def test_an_older_guest_gets_none_and_the_start_goes_on(golden: set[str]) -> None:
    golden.clear()
    env = Env()
    wanted = desired(1, compact_tokens=TOKENS)
    found = asyncio.run(start.model_body(env, wanted, PLATFORM, VM))
    assert found == {"access": "platform", "model_id": "m", "env": {"ANTHROPIC_MODEL": "m"}}
    assert env.lines == [f"early_compaction_unsupported session_id={wanted.session_id} vm_id={VM}"]


def test_the_entry_of_the_device_state_names_the_number_or_none() -> None:
    entry = wire(desired(1))
    assert "compact_tokens" not in entry
    [plain] = desired_sessions({"sessions": [entry]})
    assert plain.compact_tokens is None
    [early] = desired_sessions({"sessions": [{**entry, "compact_tokens": TOKENS}]})
    assert early.compact_tokens == TOKENS


@pytest.mark.parametrize("value", [99_999, 10_000_001, True, "150000", 150_000.0])
def test_a_number_outside_the_contract_is_no_entry(value: object) -> None:
    with pytest.raises(ValueError, match="sessions"):
        desired_sessions({"sessions": [{**wire(desired(1)), "compact_tokens": value}]})


def test_each_resume_takes_the_number_of_the_state_then(rig: Rig, golden: set[str]) -> None:
    """A task that became an orchestrator, or a choice of its task: the next resume sends what the hub names then, and
    nothing restarts the session for it."""

    async def body(env: Any) -> None:
        pk = await setup(env)
        senv = pk.kit.session_env
        first = await pk.add_session(state="suspended")
        second = await pk.add_session(2, state="suspended")
        before = dict(senv.desired or {})
        listed = [item for item in before.get("sessions", []) if item.get("session_id") not in (first, second)]
        ordered = [wire(desired(1, state="suspended", compact_tokens=TOKENS)), wire(desired(2, state="suspended"))]
        senv.desired = {**before, "sessions": [*listed, *ordered]}
        for session in (first, second):
            assert await Resumer(senv).resume(await pk.session(session)) == "resumed"
        sent = [value["model"].get("compact_tokens") for name, value in pk.guest.calls if name == "create_session"]
        assert sent == [TOKENS, None]

    run_prompts(rig, body)
