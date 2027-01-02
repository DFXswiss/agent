"""U-RUN-sessions: the boot key a guest names in its session start answer (ADR-538 sections 3 and 4, step P3;
03-api.md section 7.1; `agent_runner.sessions.bootkey`).

The runner keeps the public key in `runner.session.boot_key` and opens nothing with it; a guest without a key (a
golden before P3) leaves the column NULL and its session takes the former path; an answer whose key cannot be read
fails the start. Real store and sync runtime of the RUN-03 rig, fake guest and fake VMs (`kit.py`).
"""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_guest.schema import SchemaSet
from agent_runner.guestlink.errors import GuestProtocolError, GuestUnreachable
from agent_runner.sessions import bootkey, failure
from agent_runner.sessions.start import Starter, StartFailed, boot_key

from ..reconcile.rig import Rig, standard_world
from .kit import OTHER_VM, Kit, deciding, desired, kit, session_id, wire

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
ANSWER = "guest/sessions-create.response.json"
KEY = base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode("ascii")
OTHER = base64.urlsafe_b64encode(bytes(range(32, 64))).rstrip(b"=").decode("ascii")
PROTOCOL = failure.guest_details("create_session", GuestProtocolError("sessions"))
"""The details of an answer that is not the documented one: an unreadable boot key is such an answer and gets no
code of its own."""
UNREADABLE = [
    None,
    7,
    "",
    KEY[:-1],  # 31 bytes and a partial group
    KEY + "A",  # 33 bytes
    KEY + "=",  # padding
    KEY[:-1] + "B",  # trailing bits that are not zero
    KEY[:-2] + "+/",  # the other alphabet
    base64.urlsafe_b64encode(bytes(31)).rstrip(b"=").decode("ascii"),
    base64.urlsafe_b64encode(bytes(64)).rstrip(b"=").decode("ascii"),
]


def run(rig: Rig, body: Any) -> None:
    async def main() -> None:
        async with rig.env(standard_world()) as env:
            await body(env)

    asyncio.run(main())


async def starting(env: Any, answer: dict[str, Any]) -> Kit:
    """A session whose start reached `agent_starting` on a guest that answered `answer`; the hub lists it with its
    access order, which a start set up again provisions."""
    found = await kit(env)
    found.guest.create_answer = answer
    assert (await Starter(found.session_env).start(desired())).started
    found.session_env.desired = deciding({"sessions": [wire(desired(state="agent_starting"))]})
    found.guest.calls.clear()
    return found


def test_an_answer_without_a_key_is_a_guest_without_one() -> None:
    assert bootkey.reported({"state": "sandbox_ready"}) is None
    assert boot_key({"state": "sandbox_ready"}) is None


def test_the_key_of_an_answer_is_returned_as_the_guest_sent_it() -> None:
    answer = {"state": "sandbox_ready", "boot_key": KEY}
    assert SchemaSet(CONTRACTS).errors(ANSWER, answer) == []
    assert bootkey.reported(answer) == KEY
    assert boot_key(answer) == KEY


@pytest.mark.parametrize("value", UNREADABLE)
def test_a_key_that_is_no_x25519_public_key_is_unreadable(value: object) -> None:
    answer = {"state": "sandbox_ready", "boot_key": value}
    with pytest.raises(bootkey.Unreadable):
        bootkey.reported(answer)
    with pytest.raises(StartFailed) as failed:
        boot_key(answer)
    assert failed.value.reason == "sandbox_failed"
    assert failed.value.details == PROTOCOL


def test_the_contract_refuses_what_the_runner_refuses() -> None:
    schemas = SchemaSet(CONTRACTS)
    for value in UNREADABLE:
        assert schemas.errors(ANSWER, {"state": "sandbox_ready", "boot_key": value}) != [], value


def test_a_start_keeps_the_key_the_guest_reported(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        assert (await Starter(found.session_env).start(desired())).started
        assert (await found.stored(session_id())).boot_key == KEY

    run(rig, body)


def test_a_start_on_a_guest_without_a_key_keeps_none(rig: Rig) -> None:
    """ADR-538 section 4: a guest of a golden before P3 reports no boot key, and its session starts as before."""

    async def body(env: Any) -> None:
        found = await kit(env)
        assert found.guest.create_answer == {"state": "sandbox_ready"}
        report = await Starter(found.session_env).start(desired())
        assert report.started
        assert (await found.stored(session_id())).boot_key is None
        assert "put_credential" in found.guest.names()

    run(rig, body)


def test_a_start_whose_answer_names_an_unreadable_key_fails_and_stops_the_guest_session(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await kit(env)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY[:-1]}
        report = await Starter(found.session_env).start(desired())
        assert (report.started, report.reason) == (False, "sandbox_failed")
        sid = session_id()
        local = await found.stored(sid)
        assert (local.state, local.boot_key) == ("failed", None)
        line = f"start_failed session_id={sid} reason=sandbox_failed step=create_session guest_error=guest_protocol"
        assert any(line in text for text in found.lines), found.lines
        # the credential never reaches a guest whose answer was refused, and its session is stopped
        assert "put_credential" not in found.guest.names()
        assert ("control", (sid, "stop")) in found.guest.calls

    run(rig, body)


def test_a_start_set_up_again_keeps_the_key_of_the_new_guest(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await starting(env, {"state": "sandbox_ready", "boot_key": KEY})
        sid = session_id()
        session = await found.stored(sid)
        assert session.boot_key == KEY
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": OTHER}
        assert await Starter(found.session_env).restart(session, desired(vm=OTHER_VM))
        assert (await found.stored(sid)).boot_key == OTHER
        # and a new guest without a key leaves none behind
        found.guest.create_answer = {"state": "sandbox_ready"}
        assert await Starter(found.session_env).restart(await found.stored(sid), desired())
        assert (await found.stored(sid)).boot_key is None

    run(rig, body)


def test_a_start_set_up_again_with_an_unreadable_key_fails_that_attempt(rig: Rig) -> None:
    async def body(env: Any) -> None:
        found = await starting(env, {"state": "sandbox_ready"})
        sid = session_id()
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": 1}
        assert not await Starter(found.session_env).restart(await found.stored(sid), desired(vm=OTHER_VM))
        assert f"runner.session start_restart_failed session_id={sid} code=sandbox_failed" in found.lines
        assert "put_credential" not in found.guest.names()

    run(rig, body)


def test_a_start_set_up_again_drops_the_former_key_before_its_request(rig: Rig) -> None:
    """The row never names the old VM's key for the guest of the new VM: when the request of the start set up again
    is lost, no key is known - not the former one."""

    async def lost(env: Any) -> None:
        found = await starting(env, {"state": "sandbox_ready", "boot_key": KEY})
        sid = session_id()
        found.guest.fail["create_session"] = GuestUnreachable("sessions")
        assert not await Starter(found.session_env).restart(await found.stored(sid), desired(vm=OTHER_VM))
        assert "create_session" in found.guest.names()
        assert (await found.stored(sid)).boot_key is None

    run(rig, lost)


def test_a_start_set_up_again_on_a_guest_that_is_not_healthy_knows_no_key(rig: Rig) -> None:
    async def unhealthy(env: Any) -> None:
        found = await starting(env, {"state": "sandbox_ready", "boot_key": KEY})
        sid = session_id()
        found.guest.fail["health"] = GuestUnreachable("health")
        assert not await Starter(found.session_env).restart(await found.stored(sid), desired(vm=OTHER_VM))
        assert "create_session" not in found.guest.names()
        assert (await found.stored(sid)).boot_key is None

    run(rig, unhealthy)


def test_a_start_that_cannot_be_set_up_again_keeps_its_key(rig: Rig) -> None:
    """A session that stays on its VM (the hub names no other one) keeps the key of that VM's guest."""

    async def body(env: Any) -> None:
        found = await starting(env, {"state": "sandbox_ready", "boot_key": KEY})
        sid = session_id()
        assert not await Starter(found.session_env).restart(await found.stored(sid), desired())
        assert (await found.stored(sid)).boot_key == KEY

    run(rig, body)


def test_the_column_takes_a_public_key_or_nothing(rig: Rig) -> None:
    """Migration `20261211140332_session_boot_key`: 43 base64url characters of 32 bytes, or NULL."""

    async def body(env: Any) -> None:
        found = await kit(env)
        assert (await Starter(found.session_env).start(desired())).started
        sid = session_id()
        async with env.pool.connection() as conn:
            for value in (KEY, None, OTHER):
                await conn.execute("UPDATE runner.session SET boot_key = %s WHERE id = %s", (value, sid))
        for value in ("", KEY[:-1], KEY + "A", KEY[:-1] + "B", KEY[:-2] + "+/"):
            with pytest.raises(psycopg.errors.CheckViolation):
                async with env.pool.connection() as conn:
                    await conn.execute("UPDATE runner.session SET boot_key = %s WHERE id = %s", (value, sid))
        assert (await found.stored(sid)).boot_key == OTHER

    run(rig, body)
