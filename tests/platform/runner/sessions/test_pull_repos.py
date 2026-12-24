"""U-RUN-sessions (contracts/changes/PULL-REPOS.md; `agent_runner.sessions.pull_repos`): the start of a main session
hands its guest the repositories in which the hub knows an open pull request of its task (`pull_repos` of the device
state), on the first start and on every resume - for a prompt, the platform's wake of a `suspended` session
(`prompts.wake.wake_vm`) and a resume for a notice or an order (`Resumer.resume`) -, and only to a guest with the change
`PULL-REPOS`.

A child, a session the hub names none for, a list out of the contract's form and an older guest get nothing, and the
start succeeds in every case. Real store, starter and deliverer of the kits, fake guest and VMs; every request is
checked against `contracts/guest/`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.prompts import wake
from agent_runner.prompts.resume import RESUMED, Resumer
from agent_runner.sessions import pull_repos
from agent_runner.sessions.start import Starter

from ..prompts import kit as prompts_kit
from ..prompts.test_orchestrator_moved import _web_prompt
from ..reconcile.rig import Rig
from .kit import desired, kit, session_id
from .test_lifetime import Env, created, golden_changes, listed, run

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
REPOS = ["example-org/api", "example-org/web.app"]


def test_the_first_start_hands_a_current_guest_the_tasks_pull_repos(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(pull_repos=REPOS)]})
        await golden_changes(env, pull_repos.PULLS.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert created(found)["pull_repos"] == REPOS

    run(rig, body)


def test_an_older_guest_gets_no_pull_repos_and_the_start_succeeds(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(pull_repos=REPOS)]})
        assert (await Starter(found.session_env).start(desired())).started
        assert "pull_repos" not in created(found)
        assert f"runner.session pull_repos_unsupported session_id={session_id()} vm_id=vm-00000001" in found.lines

    run(rig, body)


def test_a_session_the_hub_names_none_for_gets_nothing(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env, desired_state={"sessions": [listed(2, pull_repos=REPOS)]})
        await golden_changes(env, pull_repos.PULLS.name)
        assert (await Starter(found.session_env).start(desired())).started
        assert "pull_repos" not in created(found)
        assert not any("pull_repos_" in line for line in found.lines)

    run(rig, body)


def test_the_resume_hands_the_guest_the_tasks_pull_repos(rig: Rig) -> None:
    """A resume (here on its own VM after a pause; a moved one builds the same request) names the list again."""

    async def body(env: Any) -> None:
        pk = await prompts_kit.setup(env, idle_seconds=3600)
        await golden_changes(env, pull_repos.PULLS.name)
        sid = await pk.add_session(state="idle")
        _named(pk, sid)
        assert await pk.deliverer.pause([sid]) == {sid: True}
        await _web_prompt(env, pk, sid, 1, "Weiter.")
        assert _resumed(pk)["pull_repos"] == REPOS

    prompts_kit.run(rig, body)


def _named(pk: Any, sid: str) -> None:
    """The device state the runner holds names `REPOS` for the session, as the hub names them in every state."""
    state = pk.kit.session_env.desired
    assert state is not None
    pk.kit.session_env.desired = {
        **state,
        "sessions": [
            {**item, "pull_repos": REPOS} if item["session_id"] == sid else item for item in state["sessions"]
        ],
    }


def _resumed(pk: Any) -> dict[str, Any]:
    """The one guest request of the resume, checked against its contract."""
    [request] = [value for name, value in pk.guest.calls if name == "create_session"]
    assert SCHEMAS.errors("guest/sessions-create.request.json", request) == []
    return dict(request)


def test_the_platforms_wake_of_a_suspended_session_hands_the_guest_the_pull_repos(rig: Rig) -> None:
    """`prompts.wake.wake_vm` (a working mode's job, a ping, a monitor run, ADR-1495 section 7) resumes a `suspended`
    session without a prompt, from the device state the runner holds: the request names the list."""

    async def body(env: Any) -> None:
        pk = await prompts_kit.setup(env, idle_seconds=3600)
        await golden_changes(env, pull_repos.PULLS.name)
        sid = await pk.add_session(state="suspended")
        _named(pk, sid)
        await wake.wake_vm(pk.deliverer, sid)
        assert (await pk.session(sid)).state != "suspended"  # the wake resumed it
        assert _resumed(pk)["pull_repos"] == REPOS

    prompts_kit.run(rig, body)


def test_a_resume_for_a_notice_or_an_order_hands_the_guest_the_pull_repos(rig: Rig) -> None:
    """`Resumer.resume` without a prompt (a continuation after a rate limit or a credit stop, the conflict watch, the
    auto-fix's and the obligations' notices) builds the same request: it names the list."""

    async def body(env: Any) -> None:
        pk = await prompts_kit.setup(env, idle_seconds=3600)
        await golden_changes(env, pull_repos.PULLS.name)
        sid = await pk.add_session(state="suspended")
        _named(pk, sid)
        assert await Resumer(pk.kit.session_env).resume(await pk.session(sid)) == RESUMED
        assert _resumed(pk)["pull_repos"] == REPOS

    prompts_kit.run(rig, body)


@pytest.mark.parametrize(
    "value",
    [
        [],
        "example-org/api",
        ["Example-Org/API"],
        ["example-org/api", "example-org/api"],
        ["no-slash"],
        [7],
        [f"example-org/repo-{n}" for n in range(pull_repos.MAX_REPOS + 1)],
    ],
)
def test_a_list_out_of_form_is_sent_to_no_guest_and_logged(value: Any) -> None:
    """A defect of the hub never fails a start: the guest's contract would refuse the whole request."""
    sid = session_id()
    env = Env({"sessions": [{"session_id": sid, "depth": 0, "pull_repos": value}]})
    assert asyncio.run(pull_repos.fields(env, sid, 0, None)) == {}
    assert env.lines == [f"pull_repos_unusable session_id={sid}"]


def test_a_child_or_no_device_state_never_gets_it() -> None:
    """Without a VM the guest counts as current (a new VM is cloned from the current golden), so only the entry and the
    depth decide here."""
    sid = session_id()
    named = {"sessions": [{"session_id": sid, "depth": 0, "pull_repos": REPOS}]}
    assert asyncio.run(pull_repos.fields(Env(named), sid, 0, None)) == {"pull_repos": REPOS}
    assert asyncio.run(pull_repos.fields(Env(named), sid, 1, None)) == {}  # a child, whatever its entry says
    assert asyncio.run(pull_repos.fields(Env(None), sid, 0, None)) == {}
    assert asyncio.run(pull_repos.fields(Env({"sessions": [{"session_id": sid}]}), sid, 0, None)) == {}
